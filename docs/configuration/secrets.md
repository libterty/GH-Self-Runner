**English** | [繁體中文](./secrets.zh-TW.md)

# Secrets

What credentials a deployment needs, where each one is kept, and what must never go into the repository. A deployment needs two GitHub PATs, one for the listener and one for the reconcile job; the Grafana admin password is generated in the cluster. How the PATs flow from the Mac to the cluster is in [Credentials](../spec/ci-runner.md#credentials); the steps to store and rotate them are in the [runner pool operations](../operations/runner-pool.md#store-a-pat-in-the-encrypted-file).

## The two PATs

Both are fine-grained PATs, created on the account that owns the served repositories, with Repository access limited to the served repositories (the repositories in `github_runner_repos`):

| PAT | Key in the vault file | Environment variable (without a vault file) | Permissions | Secret in the cluster |
|---|---|---|---|---|
| Listener | `listener` | `CI_LISTENER_PAT` | Administration: Read and write; Actions: Read-only | `ci-listener-pat` |
| Probe (used by the reconcile) | `probe` | `CI_PROBE_PAT` | Actions: Read-only; Metadata: Read-only | `ci-reconcile-pat` |

**The reconcile job reads the PAT stored under the `probe` key**: the key, `CI_PROBE_PAT`, the Ansible variable `github_runner_probe_pat` and `make ci-pat-store FOR=probe` keep the name of the probe that earlier versions ran, and the deploy copies the value into the Secret `ci-reconcile-pat`. Its permissions are Actions: Read-only and Metadata: Read-only. Nothing in the deploy checks them; a PAT left with Actions write from an earlier version keeps working, so narrow it as in [Upgrade to v0.4.0](../operations/runner-pool.md#upgrade-to-v040).

Note: whether `actions/scaleset` accepts a fine-grained PAT has not been tested yet; on the first deployment, confirm that the listener prints `reconciled`.

**Never paste a PAT into a chat, an issue, a note or anywhere else that keeps it.** The listener PAT can manage the served repositories' runners; the probe PAT can read their runs and jobs (and more, if it was never narrowed).

## Where the PATs are kept

The PATs live in `inventories/<env>/ci-runner.vault` on the administrator's Mac, encrypted with ansible-vault. **The vault file never goes into the repository, not even encrypted: the repository will be public, and a public encrypted file can be brute-forced offline.** `.gitignore` excludes it, and the vault password is never stored in the repository, on the host or in CI.

The vault file exists only on that Mac, so back it up outside the repository (for example as an attachment in a password manager). Without a backup, the only way out is to create new PATs on GitHub and store them again.

To store a PAT, on the Mac at the root of the repository:

```bash
make ci-pat-store FOR=both
```

`FOR` picks which key to write: `listener` or `probe` replaces only that one, `both` stores the same value under both. `ENV` defaults to `local`. The command asks for the PAT and the vault password without echo, never through arguments or environment variables. The full behavior is in [Where the PATs come from](../spec/ci-runner.md#where-the-pats-come-from).

## How a deployment finds the PATs

`make deploy-runner` and `make deploy-site` add `--ask-vault-pass` when the vault file exists. `deploy_runner.yml` then looks each PAT up in this order:

| Order | Source | When it is used |
|---|---|---|
| 1 | The `listener` and `probe` keys of the vault file | The vault file exists, the run is not `--check`, and it is not a removal |
| 2 | The environment variables `CI_LISTENER_PAT` and `CI_PROBE_PAT` | The vault file does not exist, or it lacks that key |
| 3 | A prompt without echo | Neither of the above |

Without the listener PAT the run stops and changes nothing. Without the probe PAT the listener is still deployed and the reconcile job is skipped. `make remove-runner` needs no PAT and never reads the vault file.

## Grafana admin password

When the Secret `grafana-admin` (`lgtm_grafana_secret`) does not exist in `monitoring`, Ansible creates it with user `admin` and a random 32-character alphanumeric password. When it exists, it is left alone, so a password the administrator changed is never overwritten. The password only reaches `kubectl` over stdin; it never passes through the Mac. Details: [Grafana admin password](../spec/observability.md#grafana-admin-password).

## What stays out of the repository

| Path | What | Why |
|---|---|---|
| `inventories/*/ci-runner.vault` | The encrypted PATs | Encrypted files can be brute-forced once public |
| `inventories/*/.ci-runner.vault.*` | Temporary files `make ci-pat-store` writes before renaming | Same as above |
| `inventories/*/hosts.yml` | Host addresses and user names | Not public |
| `inventories/*/host_vars/*.yml` (except `*.example.yml`) | Values for one host | Not public |

`make hygiene-check` blocks GitHub tokens (classic and fine-grained) and ansible-vault encrypted files in tracked files, and reports only file names and line numbers. A PAT that has been pushed anywhere counts as leaked: rotate it as in [Rotating PATs](../spec/ci-runner.md#rotating-pats) and revoke the old one.
