**English** | [繁體中文](./README.zh-TW.md)

# Architecture Decision Records (ADR)

This directory records technical decisions that are hard to reverse and had a real trade-off at the time. The format is [MADR](https://adr.github.io/madr/). See the `adr-madr` skill for how to write one.

An ADR records **why the choice was made then**. How the system works today is written in [`../spec/`](../spec/); the two do not replace each other.

## Adding an ADR

1. Copy [`_template.md`](./_template.md) to `NNNN-<kebab-case>.md`. `NNNN` is the highest existing number plus one, starting at `0001`.
2. Fill in the frontmatter: `status`, `date`, `outcome` (the decision in one sentence) and `notes` (the cost and impact). `outcome` and `notes` are copied into the index below.
3. Write the translation as `NNNN-<kebab-case>.zh-TW.md` with the same `status` and `date`, and translated `outcome` and `notes`. A translation does not take a number of its own.
4. On commit, `.githooks/pre-commit` checks the files and regenerates the index; CI runs `make docs-check` to check again. Do not edit the index by hand.

## Status

| status | Meaning |
|---|---|
| `proposed` | Being drafted, not decided yet |
| `accepted` | Decided and currently in force |
| `rejected` | Evaluated and decided against. It stays so that nobody has to evaluate the same direction again |
| `deprecated` | Was in force, is no longer the desired direction, and has no single successor ADR |
| `superseded by ADR-NNNN` | Replaced by one specific ADR |

When a decision changes, write a new ADR and set the old one's status to `superseded by ADR-NNNN`. An existing ADR can never be deleted or renamed; CI blocks that. Its body is not rewritten either, in either language; that rule is kept by review.

## One-time migration to English (2026-12)

ADR-0001 to ADR-0005 were first written in Chinese. In 2026-12 they were rewritten in English in one pass, and the English file is now the canonical record; the `.zh-TW.md` file is its Traditional Chinese translation, aligned section by section. This is the only exception to the rule that ADR bodies are never rewritten, and it changed no decision, date or status.

The Chinese text is kept in the `.zh-TW.md` files. The only changes to it are the de-identification done before the repository went public (internal repository names, commits and product names were removed, the company password manager became a generic password manager, and head counts and quantities were reworded without numbers), plus spacing fixes and section references rewritten as links.

No new ADR was written for the encrypted files. ADR-0004 stays `accepted`; a sentence at its top says this repository differs from that decision today and links to the spec.

## Index (newest first)

<!-- BEGIN_ADR_DASHBOARD -->
| ADR | Title | Status | Outcome | Consequences |
|---|---|---|---|---|
| [0005](./0005-grafana-sidecars-owned-by-the-runner-role.md) | The github_runner role ships the CI dashboard and alert rules as ConfigMaps for Grafana's sidecars, and removal deletes the rules and confirms before deleting the ConfigMaps | `accepted` | The CI Grafana dashboard and the five alert rules become labeled ConfigMaps owned by the github_runner role (in the monitoring namespace), collected by the dashboard and alert sidecars of the Grafana chart, and observability no longer carries any CI content; the sidecars are native sidecars, and RBAC uses our own Role that only reads configmaps (rbac.useExistingRole) instead of the chart's ClusterRole that includes secrets; removal first swaps in a ConfigMap holding only deleteRules, confirms Grafana has no rules left, and only then deletes the ConfigMap, followed by the dashboard and the empty CI folder; the CI folder is set by an annotation on the dashboard ConfigMap, not hard-coded in the provider. | The Grafana Pod gains two containers (128Mi each), so local needs about 256Mi more; chart 14.7.1's init-mode alert sidecar has no reload URL or credentials, which we add with env and envValueFrom and must recheck on every chart upgrade; removal has to kubectl exec into the sidecar to call Grafana's API, and when Grafana is still an old version without sidecars, removal stops at the last step; deleteRules and the native sidecars' start order were verified on local, but the behavior after moving the folder to the annotation is not verified yet. |
| [0004](./0004-encrypted-secrets-in-repo-with-ansible-vault.md) | The secrets directory's values and the CI runner's PAT are encrypted in ansible-vault format and committed, encrypted and decrypted only on the Mac with VaultLib | `accepted` | The values of the secrets directory and the CI runner's GitHub PAT are encrypted as whole files in ansible-vault format and committed to the repository (one secrets.vault per environment, the PAT separately in inventories/<production>/ci-runner.vault), which reverses 'secrets never enter version control'; encryption and decryption happen only on the administrator's Mac, calling ansible's VaultLib in-process from Python, without the ansible-vault CLI and without sops plus age; there is one shared vault password, kept in a password manager and at least 20 characters long, and neither the host, CI nor make check has it. | Old ciphertext in the git history can always be decrypted with the old password, so if the vault password leaks those values must be treated as leaked, and there is no process for rotating them yet; with the wrong ENV and both the secrets directory and the Secrets gone, a deployment creates the Secrets from another environment's values; the PAT still exists on the host as an environment variable of that deployment's processes; whole-file encryption means a diff does not show which value changed. |
| [0003](./0003-own-listener-with-two-repo-level-scale-sets.md) | The CI runner is managed by our own listener with two repository-level scale sets per repository, ordered by capacity, with the PAT in the cluster | `accepted` | The CI runner moves to our own listener (built on actions/scaleset, no ARC) that manages two repository-level scale sets per repository (<repo>-push, <repo>-pr), orders work through each scale set's capacity (push before PR), reads queued demand over REST, and runs ephemeral JIT runners, one Pod per job; the listener uses a fine-grained PAT created by a repository admin and kept in the cluster, which reverses ADR-0002's 'no PAT in the cluster'. | The PAT needs Administration write and Actions read and is tied to its creator's personal account, so CI stops when that person leaves or the PAT expires; a listener restarted without closing its session cannot open a session for about 75 seconds; reading the queue over REST uses the PAT's rate limit; which job in a scale set runs first is GitHub's choice and out of the listener's control. |
| [0002](./0002-ci-runner-as-resident-pods-in-k3s.md) | Self-hosted runner becomes resident Pods in k3s, without ARC, with an image we build into the bundle | superseded by ADR-0003 | The self-hosted runner becomes resident Pods in the ci-runners namespace of k3s, one StatefulSet per repository, registered with a one-time registration token and keeping the registration on its own PVC; no ARC, and no PAT or GitHub App private key in the cluster; the runner image is built from the official actions-runner image (by digest) and goes into the bundle; the daily restart CronJob uses a separate kubectl image pinned by digest; CI only, no secrets, repository level, removed before the repository is made public, public DNS, and auto-update off with upgrades by version are all carried over from ADR-0001. | Repository admins can still run a modified workflow in a runner Pod, and jobs in the same Pod share caches until the daily restart; concurrency and resource limits are settings adjusted by hand; NetworkPolicy is enforced by the kube-router built into k3s, and whether it blocks the private ranges and the host IP must be tested on the host with the self-check. |
| [0001](./0001-self-hosted-ci-runner-on-a-shared-host.md) | Self-hosted runner on the production host, running CI only, holding no secrets, upgraded by Ansible | superseded by ADR-0002 | Install one repository-level self-hosted runner on the production host that runs only the seven static-check jobs of ci.yml, runs no deployment and references no secret; runner auto-update is off and Ansible upgrades it from versions.yml; the playbook downloads the runner binary and apt packages directly instead of through the bundle; the runner must be removed before the repository is made public. | Every repository admin can run a modified workflow on the host as gh-runner, jobs are not isolated from each other, and a green check on this runner is not a security review; the runner must be upgraded by hand within about 30 days of a new release or it goes offline; until tested on the host, the isolation settings are only statically checked. |
<!-- END_ADR_DASHBOARD -->
