**English** | [繁體中文](./k3s-host.zh-TW.md)

# Host and k3s

This page covers the host layer: the deployment order and the checks each playbook runs before it changes anything, the required inventory values, building the bundle on the Mac and importing images airgapped, installing and configuring k3s itself, kubelet Memory QoS, how manifests are applied, and the label every object from this repository carries.

Loki, Grafana and Alloy are in [`observability.md`](observability.md). The shared pool in the cluster (namespace `ci-runners`) is in [`ci-runner.md`](ci-runner.md). Operating steps are in [`../operations/deploy.md`](../operations/deploy.md) and [`../operations/troubleshooting.md`](../operations/troubleshooting.md), and the reasons behind decisions are in [`../adr/`](../adr/).

## Overview

The deploy machine (the administrator's Mac) builds a bundle of everything the host needs: k3s, helm, the observability charts and every container image. Ansible then copies that bundle to one Linux host over SSH, installs a single-node k3s on it, and imports the images into containerd. The host never pulls from a registry: every chart and manifest uses `imagePullPolicy: Never`. On top of k3s, `deploy_observability.yml` installs the observability stack and `deploy_runner.yml` installs the shared runner pool.

## Key terms

Terms shared with other pages, and the Chinese name of each, are in [`../concepts/glossary.md`](../concepts/glossary.md).

| Term | Meaning |
|---|---|
| host | One Linux machine managed by Ansible, with an entry in `inventories/<env>/hosts.yml`. Any directory under `inventories/` that meets [the validity rule](#what-makes-an-environment-valid) is an environment. The repository ships `local` (an arm64 OrbStack machine on a Mac, the only one deployed) and the example `server`. There is no production host yet. |
| deploy machine | The machine that runs `bundle.yml`, `deploy_*.yml` and `site.yml`. It is always the administrator's Mac. Ansible connects from the Mac to the host over SSH; the repository is never copied to the host and run there. |
| cluster | The single-node k3s on the host. It runs the observability stack and the shared pool. |
| bundle | What `bundle.yml` downloads or builds on the Mac: k3s, helm, charts and images, stored in `bundle/` at the repository root (not under version control). `deploy_*.yml` only copies from `bundle/` to the host. |
| image list | `lgtm_images` in `group_vars/all/images.yml`: Loki, Grafana, Alloy, the Alloy chart's config reloader and the Grafana chart's k8s-sidecar, five images in total. Each entry is a `ref` (with tag) plus a `digest`. The shared pool's runner and tools images are built by this repository and are not on the list; see [Bundling](#bundling). |
| deploy directory (`infra_deploy_dir`) | `/var/lib/gh-self-runner`, owned by root, mode 0700. Holds `k3s-install.sh`, `manifests/`, `airgap/`, `charts/`, `bin/helm` and backups of config files. `deploy_runner.yml` creates the subdirectories it needs (`manifests/`, `airgap/`, `airgap/images/`) itself, so it also works where `deploy_k3s.yml` never ran. |
| this repository's helm (`infra_helm_path`) | `/var/lib/gh-self-runner/bin/helm`, used to install Loki, Grafana and Alloy. It is not on the PATH. |
| cluster reachable (`kube_cluster_reachable`) | A fact computed once per run. It is always true in a real run. Under `--check` it is the result of probing `k3s kubectl get --raw /readyz`, and false when that fails. |
| dry-run | `ansible-playbook --check --diff`, run by `make deploy-*-check`. |
| host architecture (`host_arch`) | The host's CPU architecture. It decides which k3s, which k3s airgap images and which helm are installed. The default is `amd64` (`group_vars/all/versions.yml`); `local` overrides it to `arm64` in `inventories/local/group_vars/local.yml`. |
| image architecture (`image_arch`) | The platform the runner and tools images are built for, and the platform the third-party digests in `images.yml` are pinned to. It is `amd64` in every environment: an arm64 host runs amd64 images through Rosetta. |

## How it works

### Deployment order

`site.yml` runs four stages. The order is the install order; there is no claim and no host lock. The entry point is `make deploy-site ENV=<env>` on the Mac:

| Order | What | Changes the host |
|---|---|---|
| 1 | Preflight: `roles/preflight` checks the inventory (see [Preflight checks](#preflight-checks)), then `disk.yml` of `observability_fs` runs as root and measures the free space of the data disk (see [`observability.md`](observability.md#disk-check)) | No; measuring the disk needs root |
| 2 | `deploy_k3s.yml`: creates `infra_deploy_dir` and its subdirectories, then installs k3s and helm | Yes |
| 3 | `deploy_observability.yml`: imports `lgtm_images`, installs Loki, Grafana (with the dashboard and alert sidecars) and Alloy | Yes |
| 4 | `deploy_runner.yml`: the shared pool and the CI dashboard and alert rules (ConfigMaps); see [`ci-runner.md`](ci-runner.md#deployment-and-registration) | Yes |

**Preflight rejects a wrong environment: when the inventory is not a [valid environment](#what-makes-an-environment-valid), `site.yml` stops before it installs k3s.** `deploy_runner.yml` checks this too, but running `deploy_k3s.yml` or `deploy_observability.yml` on its own skips the check.

Each `deploy_*.yml` can also run on its own (`make deploy-k3s`, `make deploy-observability`, `make deploy-runner`). Before it changes anything, it checks read-only that the previous one has run, so a wrong order stops instead of failing halfway through an install:

| Playbook | Checks before changing anything | When something is missing |
|---|---|---|
| `deploy_observability.yml` (pre_tasks) | The k3s node is Ready, `infra_helm_path` is a file, `infra_deploy_dir/manifests` and `charts` are directories | Stops and says to run `deploy_k3s.yml` first. Under `--check` it only warns |
| `deploy_runner.yml` | In pre_tasks: the inventory is a [valid environment](#what-makes-an-environment-valid) and the host is in its group. In the role, before the first change: the Grafana Deployment has both sidecars (see [`observability.md`](observability.md#deploying-and-removing-ci-content)), and `bundle/ci-runner-image` and `bundle/ci-tools-image` have the right format | Wrong inventory: stops. No sidecars: stops and says to run `make deploy-observability` first (under `--check` it only warns). Record file in the wrong format: stops and says to rerun `make deploy-bundle`. A missing record file gives an Ansible lookup error, not a prepared message. It does not check that the node is Ready |

**A second run of the same playbook should report no changed, except for the shared pool's two PAT Secrets (server-side apply always counts as changed).** Every task that writes compares with the current state first (manifests with `kubectl diff`, helm releases by chart version and values, images by listing containerd) and only acts on a difference.

When the PAT encrypted file exists, `make deploy-site` adds `--ask-vault-pass`, so the vault password is asked at the very start of the playbook, not after k3s and the observability stack are installed. `make deploy-site-check` does not read the encrypted file and does not ask. How the PATs are read is in [`ci-runner.md`](ci-runner.md#where-the-pats-come-from).

### Bundling

`make deploy-bundle` runs `bundle.yml` on the Mac itself (localhost). It needs no root and no `ENV`. The output goes to `bundle_dir` (`bundle/` at the repository root). It cannot run with `--check`: `--check` skips every command, so nothing would be bundled. In order:

1. Check that skopeo, `docker buildx` and helm are installed.
2. For each architecture in `bundle_host_archs` (`amd64`, `arm64`), download the k3s binary and airgap images to `bundle/k3s/<arch>/` (checked against the official `sha256sum-<arch>.txt`), and unpack helm to `bundle/helm/<version>/linux-<arch>/` (checked against the official `.sha256sum`). Then download `install.sh` from the same tag (it does not depend on the architecture; checked against `k3s_install_script_sha256`). `bundle.yml` does not read the inventory, so it does not know which architecture the target host has. It bundles both, in separate paths that do not overwrite each other, and `deploy_k3s.yml` picks one by `host_arch`.
3. Download the Loki, Grafana and Alloy charts with `helm pull` and check them against `lgtm_charts.*.sha256`.
4. Save `lgtm_images` by digest as OCI archives with `skopeo copy --preserve-digests`. Each archive is written to a temporary file first and renamed only on success, so a failure midway never leaves a file that looks complete.
5. Build the runner and tools images with `docker buildx build --platform linux/<image_arch>`, save them as tarballs, and write the name and tag to a record file.
6. Remove group and other permissions from every file, then write `SHA256SUMS` under umask 077. When nothing changed, the file is not replaced and no change is reported.

The shared pool's two images:

| Image | Dockerfile | Tag | Record file |
|---|---|---|---|
| Runner image `gh-self-runner-runner` | `images/ci-runner/`. The official base image is pinned by the digest of its linux/amd64 manifest (its only external anchor) | The runner version plus the first 12 characters of the sha256 of the Dockerfile and entrypoint script | `bundle/ci-runner-image` |
| Tools image `gh-self-runner-tools` (listener and reconcile) | `images/ci-tools/`, with `ci-scheduler/` as the build context. The golang and distroless base images are pinned by digest | The first 12 characters of the sha256 of the Dockerfile plus every file in `ci-scheduler/` (excluding `*_test.go`). The image holds the binaries `/listener` and `/reconcile`. | `bundle/ci-tools-image` |

Files already downloaded are not fetched again. Every version is pinned in `group_vars/all/versions.yml`:

| Component | Version |
|---|---|
| k3s | `v1.37.3+k3s1` |
| helm | `v4.3.2` |
| `host_arch` (default) | `amd64`; `local` uses `arm64` |
| `image_arch` | `amd64` |

`--preserve-digests` must stay. Many images on registries have a Docker v2 manifest, and by default skopeo converts it to an OCI manifest when it writes an OCI archive. The digest changes with it, and the digest check after import fails.

**The digests in `images.yml` MUST be single-platform `linux/amd64` manifests, not multi-platform indexes: without `--all`, skopeo saves only the current platform's manifest from an index, so the saved digest is the platform manifest's and does not match the index, and the check after import deletes the image and stops.**

Host architecture and image architecture are two separate variables. On `local` the OrbStack machine is arm64: k3s and helm are arm64, the images stay amd64 and run through Rosetta on the arm64 node. By default `ctr images import` imports only images of the host architecture, so the import always passes `--platform linux/<image_arch>`. Without it, a single-platform tarball that buildx saved with `type=docker` (the runner and tools images) is filtered out entirely, and ctr only answers `image might be filtered out`. The runner and tools image tags do not include the architecture: **if you change `image_arch` without deleting the old tarballs in `bundle/images/`, bundling keeps using the old ones.**

### Bundle trust boundary

`SHA256SUMS` is produced by the same bundle it describes, so it only guards against corruption in transit, not against someone who changed the bundle. Therefore:

- Before importing images, `airgap_images` stops if `bundle/` or `SHA256SUMS` is writable by group or other. The last bundling step already removes those permissions, so a umask of 002 on the Mac does not matter.
- Third-party images are also anchored to the digests in `images.yml`, and charts to the sha256 in `versions.yml`. Both are checked again after they are copied to the host.
- The runner and tools images are anchored only by the base image digests pinned in their Dockerfiles. Packages that the Dockerfiles install with apt are not pinned, so each bundle may get a different patch version.

### Airgap image import

The calling playbook passes `airgap_images_list` (third-party images) to `roles/airgap_images`; the role stops when it is not given. The shared pool also passes `airgap_images_built_records`, the record files in `bundle/` for the images this repository builds.

1. List the images already in containerd (namespace `k8s.io`). Images on the list that are already there are not imported again.
2. For each missing image: copy the tarball to `infra_deploy_dir/airgap/images/`, run `sha256sum --check` with its line from `SHA256SUMS`, run `k3s ctr images import`, then delete the tarball.
3. Check the digest of every third-party image in containerd on every run, whether or not this run imported it. On a mismatch, run `ctr images rm` first and then stop, so the next run imports it again.
4. When the digest matches and containerd has no name `<repository>@<digest>`, add it with `ctr images tag`.

Step 4 is required: `ctr images import` only creates `name:tag`, while a Pod references `name:tag@sha256:…`. The CRI finds the image only through the `name@sha256` name; without it the Pod stays in `ErrImageNeverPull`.

Every chart and manifest uses `imagePullPolicy: Never`, so the host never pulls from a registry. A missing image leaves the Pod in `ErrImageNeverPull` instead of quietly reaching the network.

### k3s install and config

`roles/k3s` runs unconditionally in `deploy_k3s.yml`:

1. Read `/usr/local/bin/k3s --version`. If the installed version is newer than `k3s_version`, stop (no downgrades). If the file exists but its version cannot be read, also stop. This step really reads the version under `--check` too.
2. Copy the binary, the k3s airgap images and `install.sh` (to `infra_deploy_dir/k3s-install.sh`).
3. Before overwriting `/etc/rancher/k3s/config.yaml`, the Traefik config file or the kubelet Memory QoS drop-in, back up the original as `.bak-<time>` and print the diff, with values on lines that mention token, secret, password, psk or key masked.
4. Run `install.sh` with `INSTALL_K3S_SKIP_DOWNLOAD=true` (skipped when `/etc/systemd/system/k3s.service` already exists).
5. Start k3s, enable it at boot, and wait for the node to be Ready (up to 300 seconds).
   When it is not Ready by then, show kubectl wait's last message, the k3s service state (`ActiveState`, `SubState`, `NRestarts`) and the last 20 lines among the last 200 lines of `journalctl -u k3s` that carry `level=fatal`, `level=error` or a klog `E` prefix, with every `key=value` or `key: value` whose key mentions token, secret, password, psk or key replaced by `<masked>`; then stop. Under `--check` it does not wait, so none of this runs.

k3s settings:

| Setting | Value | Effect |
|---|---|---|
| `write-kubeconfig-mode` | `0600` | Only root can read `/etc/rancher/k3s/k3s.yaml` |
| `cluster-cidr` | `10.42.0.0/16` | Pod addresses. The shared pool's egress rules rely on it falling inside the blocked `10.0.0.0/8` |
| `service-cidr` | `10.43.0.0/16` | Same as above |
| `secrets-encryption` | `true` | Secrets are encrypted in the k3s database. The key is on the same disk, so this does not stop someone who takes the whole disk |

The Traefik, ServiceLB and local-path-provisioner bundled with k3s are all kept. The shared pool has no HTTP service exposed outside, so Traefik is only tightened, through the HelmChartConfig in `/var/lib/rancher/k3s/server/manifests/traefik-config.yaml`: port 80 is not exposed, the access log records neither the URL path nor any header, and version checks and anonymous usage reporting are off.

ServiceLB opens Traefik's port 443 on the host through a hostPort. **If another service on the host already listens on 443 (even on 127.0.0.1), connections to the host's port 443 go to Traefik after deployment, and that service never reports an error; it just stops receiving connections on 443.**

### Resource protection

The observability stack and the shared pool share one host. When the host runs short, CI must be the first to be slowed down and the first to be killed.

**The observability stack is Guaranteed QoS**: every container, including the config reloader the Alloy chart injects, has cpu and memory requests equal to limits. The values are in `lgtm_resources` in `group_vars/all/lgtm.yml`. The shared pool's runner, listener and reconcile are Burstable on purpose and use PriorityClass `ci-runner-low` (see [`ci-runner.md`](ci-runner.md#resource-limits)). `tests/test_guaranteed_qos.py` renders the Pods the charts really produce and checks each one; the exception list is empty. To verify on a host, look at the Pod's `.status.qosClass` and its cgroup, not at config files.

**Memory QoS**: the k3s kubelet is configured with `memoryThrottlingFactor` and `memoryReservationPolicy`, so Burstable Pod cgroups get `memory.high`. `roles/k3s` writes the settings as a kubelet drop-in, `/var/lib/rancher/k3s/agent/etc/kubelet.conf.d/20-memory-qos.conf`, which k3s loads through `--config-dir` after its own `00-` and `10-` files (file-name order). Before writing, the role checks that the factor is between 0 and 1 and that the policy is `None` or `TieredReservation`; when it rewrites the file it backs it up and prints the diff first. The values are in `group_vars/all/k3s.yml`: `k3s_memory_qos_enabled: true`, `k3s_memory_throttling_factor: 0.9`, `k3s_memory_reservation_policy: "None"`. When `k3s_memory_qos_enabled` is set to false, the drop-in is backed up and then deleted.

- The feature gate is on by default in 1.37, but without these two fields `memory.high` is not written.
- It requires cgroup v2.
- The effect is that CI is slowed down first when its memory nears the limit. **Going over `memory.max` still gets a container OOM killed; reading Memory QoS as "CI is never OOM killed" leads to the wrong conclusion that other services are safe when CI memory spikes.**
- The setting applies to the whole host: every Burstable Pod gets `memory.high = request + factor x (limit - request)`, and Guaranteed Pods are not affected. Containers that were already running before the restart do not get it.
- If the kubelet fails to start, follow the runbook to roll back the setting and wait for the node to recover; do not deploy anything else.

**Eviction and OOM order**:

- When the kubelet evicts Pods for lack of memory, CI Pods (Burstable, PriorityClass `ci-runner-low`) go first.
- PriorityClass only affects the kubelet's eviction order, not which process the kernel OOM killer picks. The kernel uses the OOM score that QoS sets, which is why the observability stack must be Guaranteed.

**Disk**: runner Pods have `ephemeral-storage` requests and limits (2Gi and 25Gi), and the `ci-runners` ResourceQuota caps the total (see [`ci-runner.md`](ci-runner.md#resource-limits)). A Pod that goes over is evicted instead of pushing the node into DiskPressure. An emptyDir `sizeLimit` does not cover a container's writable layer or its stdout log, so both are needed. These values are provisional.

### Applying manifests

Every manifest is applied through `roles/kube/tasks/apply.yml`:

1. Write the rendered content to `infra_deploy_dir/manifests/<name>.yaml` (0600).
2. Compare the content of this run with `k3s kubectl diff --server-side --force-conflicts --field-manager=gh-self-runner --filename -` over stdin. Exit code 0 means no difference, 1 means a difference, and anything above 1 is a failure.
3. When the exit code is 0, read the live objects with `k3s kubectl get --filename - --ignore-not-found --output jsonpath=...` (stdin again; read-only) and collect their `kubectl.kubernetes.io/last-applied-configuration` annotations. The jsonpath covers both a List (several documents) and a single object.
4. Run `kubectl apply` with the same three flags and report changed when the exit code is 1, or when step 3 found any annotation left.

Changed is decided from the diff and the annotation read, not from the apply output.

- **Server-side apply.** The server compares the object with the field owners it records, so defaults the server fills in (a ValidatingAdmissionPolicy, a PV's `claimRef`) do not show up as a difference.
- **One fixed field manager**, `kube_field_manager: gh-self-runner` in `roles/kube/defaults/main.yml`, used by both diff and apply. It must not be the default `kubectl`: with that manager, `diff --server-side` reports a difference on every run for objects that still carry the client-side `last-applied-configuration` annotation, because the API server keeps syncing that annotation.
- **`--force-conflicts`.** Fields first written by `kubectl-client-side-apply` (for example `.spec.matchConstraints` of the `ci-runner-admission` policy) would otherwise make the diff fail with a conflict. This role is the only owner of these objects, so taking the fields over is intended.
- **Size.** Server-side apply stores `managedFields` next to the object. `tests/test_kube_apply.py` checks that every rendered object (dashboard, alerts, admission and the rest) is below 200,000 bytes of JSON.
- **Migration.** The diff alone cannot migrate: for an object whose content did not change, `kubectl diff --server-side` returns 0 even while the object is still owned by `kubectl-client-side-apply`. So the annotation read in step 3 is the marker of the old state. The first deploy after this change applies each such object once: ownership moves to `gh-self-runner` (`managedFields` holds only `gh-self-runner/Apply`) and the last-applied annotation is removed. The next run finds no annotation and reports no change. Under `--check` the apply is skipped as usual and a warning names the manifest that a real run would migrate. Verified by hand on `local` on 2026-12-19: one `kubectl apply --server-side --force-conflicts --field-manager=gh-self-runner` per object migrates it fully.
- **Never `kubectl apply -f` the whole `/var/lib/gh-self-runner/manifests` directory.** It also holds stale files from earlier runs (for example a manifest with only `deleteRules` for alerts, and an old dashboard file), which would overwrite live objects. Apply one current file at a time, with the same three flags.
- The two PAT Secrets are not applied through kube; they already use server-side apply with the default manager and always report changed.

- **Secrets are never applied through kube**, because the manifest is written to a file on the host. Secrets always go to `kubectl` over stdin instead.
- The caller MUST render the template into a string with `set_fact` and pass that in. Writing `lookup('template')` in the vars of `include_role` is evaluated lazily, so it looks for the template in the `kube` role and picks up the wrong one when names collide (`tests/test_include_role.py` locks this with a real ansible-core).

## Configuration

The host, k3s and version variables and their defaults are listed in [`../configuration/inventory.md`](../configuration/inventory.md).

### Preflight checks

Preflight (`roles/preflight`) only runs asserts, plus one read-only `find` on the control node (see [What makes an environment valid](#what-makes-an-environment-valid)). It changes nothing on the host and needs no root. Its play gathers only the most basic facts (`gather_subset: ["!all"]`), to compare the host architecture:

| Check | Rule | On violation |
|---|---|---|
| Environment | The inventory is a [valid environment](#what-makes-an-environment-valid): under `inventories/<env>/` of this repository, a valid name, and `group_vars/<env>.yml` exists | Stops, says which rule failed and lists the valid environments it found |
| Host in the environment's group | The host is in the `<env>` group (`group_names` contains the inventory directory name). Otherwise `group_vars/<env>.yml` is not loaded | Stops and says to place the host as in `hosts.example.yml` |
| `host_arch` | In `bundle_host_archs` (`amd64`, `arm64`) | Stops |
| `image_arch` | `amd64` or `arm64` | Stops |
| Real host architecture | The `architecture` fact (`x86_64` mapped to `amd64`, `aarch64` to `arm64`) equals `host_arch` | Stops and prints both values |
| `lgtm_min_free_gb` | A number not less than 0 (a string passed with `-e` is accepted) | Stops |

Preflight runs only in `site.yml`. Running `deploy_k3s.yml` on its own does not check the architecture, and a host that is not in its environment's group gets the default `amd64` k3s. The environment checks, including the group check, also run in the pre_tasks of `deploy_runner.yml` ([What makes an environment valid](#what-makes-an-environment-valid)).

### What makes an environment valid

An environment is the directory that holds the inventory file. `site.yml` (in preflight) and `deploy_runner.yml` (in pre_tasks) run the same checks from one task file in `roles/preflight`, before any task changes the host: the three rules below and the check that the host is in the group `<env>`. Facts are gathered before these checks, so Ansible does connect to the host first. Before the asserts, a read-only `find` on the control node lists the directories under `inventories/`, so the failure messages can name the valid environments. An environment `<env>` is valid when all three hold:

1. The inventory file is directly under `inventories/<env>/` of this repository: `inventory_dir`, resolved, equals `playbook_dir` resolved plus `/inventories/<env>`.
2. `<env>` matches `^[a-z][a-z0-9_]*$`, so it is also a valid Ansible group name.
3. `inventories/<env>/group_vars/<env>.yml` exists.

The host must also be in the group `<env>` (see [Preflight checks](#preflight-checks)), and `deploy_runner.yml` run on its own checks that too. There is no list of allowed environments: adding one means creating files under `inventories/<env>/` only, and changes no tracked file outside it.

| Given | When | Then |
|---|---|---|
| `inventories/<env>/hosts.yml`, `group_vars/<env>.yml`, and the host under `all.children.<env>.hosts` | `make deploy-site` or `make deploy-runner` with `ENV=<env>` | The environment checks pass |
| `group_vars/<env>.yml` is missing | `site.yml` or `deploy_runner.yml` | Stops; the message names the missing file and lists the valid environments found under `inventories/` |
| The inventory file is outside `inventories/` of this repository (for example `ansible-playbook -i /tmp/x/hosts.yml`) | `site.yml` or `deploy_runner.yml` | Stops; the message says the inventory must be `inventories/<env>/hosts.yml` in this repository |
| The directory name breaks the pattern (for example `Prod-1`) | `site.yml` or `deploy_runner.yml` | Stops; the message gives the pattern |

`deploy_k3s.yml` and `deploy_observability.yml` run on their own (`make deploy-k3s`, `make deploy-observability`) do not run these checks, as for the rest of preflight: an invalid environment can change the host through them. Only `make deploy-site` and `make deploy-runner` are guarded.

The repository ships two tracked environments:

| Environment | Machine it is sized for | Hard max | Quota (CPU limits, memory limits, Pods, ephemeral-storage requests, ephemeral-storage limits) |
|---|---|---|---|
| `local` | arm64 OrbStack machine on a Mac: 8 cores, about 8 GiB, about 17 GiB free disk; amd64 images through Rosetta | 2 | 4500m, 4608Mi, 4, 4176Mi, 51392Mi |
| `server` | native amd64 Linux host: 8 vCPU, 16 GiB, 100 GB disk | 4 | 8500m, 8704Mi, 6, 8272Mi, 102592Mi |
| `ci` | GitHub-hosted `ubuntu-24.04` runner of a public repository: 4 vCPU, 16 GiB; the runner is both control machine and host (`ansible_connection: local`) | 2 | 4500m, 4608Mi, 4, 4176Mi, 51392Mi |

`server` keeps every other default: `host_arch` `amd64`, `github_runner_listener_settings` (`perRepoMax` 3, `capacityMin` 2), `lgtm_resources`, `lgtm_disk` (PVCs 12 GiB in total) and `lgtm_min_free_gb` (25). Its memory budget, written as comments in `inventories/server/group_vars/server.yml`: about 1536 MiB for the system and k3s, 2432 MiB for the observability stack, 512 MiB for the listener and the reconcile, 4 runners at 2048 MiB, about 3712 MiB left. Its example files are `inventories/server/hosts.example.yml` (one host `gh-self-runner-server`, an address in `192.0.2.0/24`, a placeholder `ansible_user`) and `inventories/server/host_vars/gh-self-runner-server.example.yml`. `server` has not been deployed to a host.

The environment tests treat only directories with files tracked by git as environments (`git ls-files inventories/`), so an untracked `inventories/<env>/` of an administrator is neither sized nor compared with the expected list. It is not invisible to `make check`: the YAML parse test and `ansible-check` still read every file they find under `inventories/`. A tracked directory without `group_vars/<env>.yml` fails the tests. For every tracked environment they check the `validate.yml` quota sums, that `github_runner_max_runners + 2` fits in `github_runner_quota_pods`, and that `perRepoMax` is at most `github_runner_max_runners`. A failure names the environment and the value that does not fit.

### Where inventory values go

Overrides of the defaults in `group_vars/all/` go in one of two places:

| Where | Under version control | What |
|---|---|---|
| `inventories/<env>/group_vars/<env>.yml` | Yes | Settings shared by the environment (host architecture, resources). No host addresses or user names |
| `inventories/<env>/host_vars/<host>.yml` | No | Values that belong to one host and should not be public |

**Inventory values MUST go in these two places, not in `all.vars` of `hosts.yml` or in `inventories/<env>/group_vars/all.yml`: both rank below `group_vars/all/` next to the playbook, so a value there is overridden by the default without any warning.** `inventories/<env>/group_vars/<env>.yml` is an inventory group_vars for a named group (not `all`), which ranks above the playbook's `group_vars/all/`. `tests/test_inventories.py` uses a real ansible-core to confirm that the `local` values override the defaults.

The real `hosts.yml` and `host_vars/<host>.yml` are not under version control (`.gitignore` excludes them); the repository only has `*.example.yml` and `group_vars/<env>.yml`. The example file name differs from the host name on purpose, so Ansible never loads it as real host_vars. Every `make deploy-*` needs `ENV=<env>`. When it is missing, the environment does not exist, or `hosts.yml` or a filled-in host_vars file is missing, `deploy-inventory` stops before calling Ansible and says what is missing.

## Contracts

### Host prerequisites

| Item | Needed by | When missing |
|---|---|---|
| An account that the Mac can log in to over SSH | Every `deploy_*.yml` and `site.yml` | Cannot connect |
| `python3` | Ansible modules and the `observability_fs` disk check | Stops at the first task that needs Python |
| sudo (Ansible `become`) | Every `deploy_*.yml` | Add `ANSIBLE_ARGS=-K` when it asks for a password |
| cgroup v2 | Memory QoS | `memory.high` is not written |
| Outbound access to `api.github.com` | The private-repository check in `deploy_runner.yml`; see [`ci-runner.md`](ci-runner.md#deployment-and-registration) | Stops at that check |
| A stable IPv4 address, or rerun `make deploy-runner` after it changes | `deploy_runner.yml` reads the node's IPv4 InternalIP once and writes it into the NetworkPolicy `ci-listener-egress` (`<node IP>/32`, ports 6443 and 10250) and the listener's `kubeletUrl`; see [`ci-runner.md`](ci-runner.md#runner-pod-network) | **Nothing reports the change: the listener keeps running with the old address, cannot read node usage and starts only `capacityMin` runners (`usage_ok: false`).** Its calls to the kube API are probably blocked too, so runner Pods may not be created at all (Not verified; how to confirm is in [`troubleshooting.md`](../operations/troubleshooting.md#queueing-or-wrong-concurrency)) |

On the Mac: skopeo, docker with buildx and helm (for bundling), and uv (`make deploy-*` runs the pinned ansible-core 2.22.1 with `uvx`). `make doctor` lists what is missing.

### Paths on the host

| Path | Owner and mode | Content |
|---|---|---|
| `/var/lib/gh-self-runner` and its subdirectories | root, 0700 | `k3s-install.sh`, `manifests/`, `airgap/`, `charts/`, `bin/helm` |
| `/etc/rancher/k3s/config.yaml` | root, 0600 | k3s config |
| `/var/lib/rancher/k3s/server/manifests/traefik-config.yaml` | root, 0600 | Traefik's HelmChartConfig |
| `/var/lib/rancher/k3s/agent/etc/kubelet.conf.d/20-memory-qos.conf` | root, 0600 | The kubelet Memory QoS drop-in |
| `/etc/rancher/k3s/k3s.yaml` | root, 0600 | The k3s admin kubeconfig, used by Ansible and this repository's helm |

The observability stack's paths on the host are in [`observability.md`](observability.md). The shared pool puts no files on the host, except on a host with AppArmor, where it installs `/etc/apparmor.d/gh-self-runner-runner` (root, `0644`) and loads it (see [`ci-runner.md`](ci-runner.md#runner-pod-apparmor-profile)). Removing the pool unloads and deletes that file, and also deletes the `/etc/apparmor.d/ci-runner` left by an earlier version (see [`ci-runner.md`](ci-runner.md#removing-the-pool)).

### Labels

Every object this repository creates carries `gh-self-runner/managed-by: gh-self-runner` (`infra_managed_by`). The value records who installed it, not who owns it. It is on the `monitoring` namespace, its NetworkPolicy and the Grafana sidecar Role, the Grafana admin Secret, the CI dashboard and alert ConfigMaps (created by `github_runner`), every object in `ci-runners`, and the shared pool's cluster-scoped objects. The runner Pods the listener creates carry the same label (the value is written in `ci-scheduler/internal/kube/pod.go`).

**When you change `infra_managed_by`, change `managedByValue` in `pod.go` too: each side has its own copy, and if they drift apart the runner Pods' label no longer matches the other objects, with no error anywhere.**

Grafana's two sidecars select ConfigMaps by two other labels: `gh-self-runner/grafana-dashboard: "true"` and `gh-self-runner/grafana-alert: "true"`. See [`observability.md`](observability.md#grafana-dashboard-and-alert-sidecars).

## Limitations

### What dry-run can verify

A real run always assumes the cluster exists and lets the original task fail if it cannot be read. Under `--check`, every step that reads the cluster first looks at `kube_cluster_reachable`. When the cluster cannot be read (k3s is not installed, or it is installed but the API does not answer), the step is skipped with a `[WARNING] --check: …` line so the dry-run can finish. What is skipped:

| Component | Not verified |
|---|---|
| k3s | Starting k3s and waiting for the node to be Ready |
| kube | Each manifest's difference from the cluster |
| airgap_images | Which images and digests containerd already has (every image on the list is treated as one to import) |
| observability_fs | See [`observability.md`](observability.md#what-dry-run-can-verify) |
| github_runner | Whether Grafana has the sidecars, the PAT hash of the running listener, the manifests' differences |

When the cluster can be read, `kube` still cannot compare a manifest whose namespace or CRD this run would create: under `--check` it warns and moves on, while a real run creates the namespace first and then applies.

A dry-run on a host without k3s still needs a built `bundle/`. `tests/test_check_mode.py` runs `--check` with a real ansible-core against a localhost that has no k3s, and confirms the observability part finishes and prints what it skipped.

## Verification status

- **Locked by tests**: every `make check` runs syntax-check, ansible-lint (production profile) and pytest. pytest renders the templates and evaluates the conditions with jinja2 without connecting to a host; `tests/test_check_mode.py` runs a real ansible-core `--check` with no cluster. CI runs the same set.
- **Verified on `local`** (the arm64 OrbStack machine): on 2026-12-18 `make deploy-site ENV=local` ran from a clean machine to `failed=0`, and a second run changed only the two PAT Secrets (recorded in [`ci-runner.md`](ci-runner.md#verification-status)). Checked by hand before that: the system Pods of arm64 k3s v1.37.3+k3s1 come up; an arm64 node can import and run amd64 images (Rosetta); the kubelet's `/stats/summary` reports the node's memory and CPU usage; the kernel has no AppArmor and no PSI, and has cgroup v2.
- **Verified on `local` through Ansible (2026-12-19)**: three `monitoring` objects put back into the client-side state (`kubectl apply` without `--server-side`) were migrated by the next `make deploy-observability ENV=local` (`changed=3`, one per manifest; annotation removed, managedFields only `gh-self-runner/Apply`), and the run after it reported `changed=0`. Removing a label from a template removed it from the live object on the next run, so no field stays co-owned after the migration.
- **Verified on `local` (2026-12-19)**: Memory QoS. The kubelet's configz on the host showed `memoryThrottlingFactor: 0.9`, read from `/var/lib/rancher/k3s/agent/etc/kubelet.conf.d/20-memory-qos.conf` (cgroup v2, systemd cgroup driver). A Burstable Pod created after the restart (the v0.3 probe Pod, which had the same requests and limits as today's reconcile Pod: requests 64Mi, limits 256Mi) got container `memory.high` = 248299520 bytes (236.8Mi = 64 + 0.9 x (256 - 64)) and `memory.max` = 256Mi; the pod-level cgroup keeps `memory.high=max`. A runner Pod itself was not caught because it lives only a few seconds, but the same formula applies to it (about 1.9Gi for requests 1Gi, limits 2Gi).
- **Verified on a native amd64 host by the compatibility workflow (2026-12-20, [run](https://github.com/libterty/GH-Self-Runner/actions/runs/50621357231))**: on a GitHub-hosted `ubuntu-24.04` runner (kernel 7.0.0-1020-azure, AppArmor enabled, cgroup v2, 4 CPUs, 15983 MiB, 104 GB free after removing preinstalled toolsets) `make deploy-bundle`, `make deploy-k3s ENV=ci` and `make deploy-observability ENV=ci` ran from scratch with `failed=0`, the second run of both reported `changed=0`, every `monitoring` Pod was `Ready` with `.status.qosClass` `Guaranteed`, and `make deploy-runner-check ENV=ci` ended with `failed=0`. The first runs found that a second deploy of k3s reported `changed=3` on a fresh host (the scratch copy for the config diff); fixed.
- **Not yet verified**: `make deploy-k3s` and `make deploy-site` on a native amd64 host outside CI (#61). The shared pool alone was deployed on a native amd64 Ubuntu 26.04 host with AppArmor, onto a k3s cluster this repository did not install; that is recorded in [`ci-runner.md`](ci-runner.md#verified-on-a-native-amd64-host).

### Compatibility workflow

`.github/workflows/compatibility.yml` deploys to a fresh native amd64 host on every relevant change. It runs on pull requests that are not drafts, pushes to `main` and `workflow_dispatch`, only when a path under `roles/`, `group_vars/`, `inventories/`, `images/`, `ci-scheduler/` or `scripts/`, a playbook at the root, the `Makefile`, `ansible.cfg` or the workflow itself changed. A newer push to the same ref cancels the older run. It uses no secret and has only `contents: read`.

| Job | Runner | What it checks |
|---|---|---|
| Linux | `ubuntu-24.04`, `timeout-minutes: 60` | Frees disk by removing preinstalled toolsets, records kernel, AppArmor, cgroup version, CPU, memory and free disk in the job summary, then with `ENV=ci`: `make deploy-bundle`, `make deploy-k3s`, `make deploy-observability`; both deploys again with `changed=0`; every Pod in `monitoring` `Ready` with `.status.qosClass` `Guaranteed`; `make deploy-runner-check` with no PAT |
| macOS | `macos-latest`, `timeout-minutes: 30` | `make test` with `CI` unset (tests that need docker are skipped and listed, as on a Mac without docker), then `make ansible-check` |

It does not deploy the shared pool for real, run `runner-selftest.yml`, or test Windows, WSL2 or arm64 Linux.
