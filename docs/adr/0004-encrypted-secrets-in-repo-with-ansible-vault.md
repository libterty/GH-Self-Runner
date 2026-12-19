---
status: "accepted"
date: 2026-12-17
outcome: "The values of the secrets directory and the CI runner's GitHub PAT are encrypted as whole files in ansible-vault format and committed to the repository (one secrets.vault per environment, the PAT separately in inventories/<production>/ci-runner.vault), which reverses 'secrets never enter version control'; encryption and decryption happen only on the administrator's Mac, calling ansible's VaultLib in-process from Python, without the ansible-vault CLI and without sops plus age; there is one shared vault password, kept in a password manager and at least 20 characters long, and neither the host, CI nor make check has it."
notes: "Old ciphertext in the git history can always be decrypted with the old password, so if the vault password leaks those values must be treated as leaked, and there is no process for rotating them yet; with the wrong ENV and both the secrets directory and the Secrets gone, a deployment creates the Secrets from another environment's values; the PAT still exists on the host as an environment variable of that deployment's processes; whole-file encryption means a diff does not show which value changed."
---
**English** | [繁體中文](./0004-encrypted-secrets-in-repo-with-ansible-vault.zh-TW.md)

# The secrets directory's values and the CI runner's PAT are encrypted in ansible-vault format and committed, encrypted and decrypted only on the Mac with VaultLib

> Provenance: this ADR was carried over from another private repository. Its original context is that repository (a host that also runs other production services), not this one. The decision and its reasoning are kept as written; only the company, host and repository names were replaced with neutral wording, and the ADR numbers were changed to this repository's numbers. The PRDs, issues, reports, file paths and ADRs that were not carried over live in the original repository and may not exist here. For the current state of this repository, see [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md).

**This repository does not follow this decision today:** the repository is public, so the encrypted files are not committed here; the current state is in [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md).

## Context and Problem Statement

The database passwords and the S3 access keys exist only in the host's secrets directory `/etc/<repo>/secrets/` and in the cluster's Secrets. The production host is its own deployment machine (`ansible_connection: local`), so if its disk fails, or it is reinstalled without moving them first, these values cannot be recovered; looking up an account's password also means logging in to the host and running `sudo cat`. The CI runner pool's GitHub PAT exists only in a cluster Secret and in a plaintext file on the deployer's Mac, and every `make deploy-runner` has to pipe it in from that file.

Until this decision, the repository's rule was "secrets never enter version control; they stay only on the deployment machine" (README, `.rulesync/rules/overview.md`). What has to be decided: where the second copy of these values lives, how it is encrypted, who can decrypt it, how the vault password is kept, and what can be done if it leaks. The requirements and acceptance criteria are in the original repository's PRD `2026-12-09-encrypted-secrets-backup`, and the decision numbers D1 to D12 follow that PRD's decision log.

## Decision Drivers

* When the host's disk fails, a new cluster must be able to reuse the same credentials, and administrators must be able to look up values without logging in to the host.
* Nothing on the host may be able to decrypt: the host is shared and is also the deployment machine; CI and `make check` must not need the vault password.
* No extra packaging and no extra service to maintain: the host cannot reach an external secret manager, and we do not want the airgap bundle to carry more binaries.
* Values and the vault password do not enter argv, environment variables, files, shell history or logs (the step that sends the PAT to the host is the only exception, see below).
* The PAT needs a fixed rotation procedure: the classic PAT expires on 2027-03-16, and the fine-grained PAT will need rotating too once approved.

## Considered Options

* Encryption tool
  * ansible-vault format, whole-file encryption, calling ansible's VaultLib in-process from Python on the Mac
  * ansible-vault format, calling the `ansible-vault` CLI with `--ask-vault-pass` every time
  * sops plus age, encrypting value by value
* Where the second copy lives
  * Encrypted and committed to the repository
  * Not in the repository, kept in a password manager
* Which file holds the PAT
  * Separately in `inventories/<production>/ci-runner.vault`
  * In the same `secrets.vault` as the secrets directory's values

## Decision Outcome

Chosen option: "whole-file encryption in ansible-vault format, encrypted and decrypted on the Mac with VaultLib, the encrypted files committed to the repository, and the PAT separately in `ci-runner.vault`".

* **ansible-vault format, not sops plus age** (D1): exporting and encrypting both happen on the Mac (D3), so the host needs no ability to encrypt and sops's benefit of "only the public key on the host" does not apply. ansible-vault already comes with Ansible, so there is no need to package two more binaries, sops and age.
* **VaultLib in-process, not the `ansible-vault` CLI** (D8, changed by the user on 2026-12-16): an export first decrypts the old file to compare and then encrypts the new one, so the CLI would ask for the password 3 times; `encrypt` also accepts New and Confirm entries that match each other but differ from the real password, silently switching the file to a new password that the original password can no longer decrypt next time. "Bash reads the password once and feeds it to the CLI through `--vault-password-file /dev/fd/3`" was not chosen either: ansible checks whether the password file is executable, and we were not confident of its behavior on that path. The tool is `scripts/secrets_vault.py`, called by `make secrets-backup`, `secrets-restore`, `secrets-show`, `ci-pat-store` and `ci-pat-deploy`; each run asks for the vault password once at a terminal prompt without echo. Changing the vault password still uses `ansible-vault rekey`: it is a one-off manual operation, the new password has a confirmation prompt, and it does not go through the export's comparison.
* **Whole-file encryption, not value by value** (D6): hygiene-check only needs to see whether the first line is `$ANSIBLE_VAULT;1.1;AES256`. Value-by-value encryption (`encrypt_string`) keeps the key names visible, but the file itself is plaintext YAML, so each value would have to be checked.
* **Encrypted and committed to the repository, reversing "secrets never enter version control"**: only the repository gives a second copy off the host, and CI can verify that the files really are ciphertext. With only a password manager, restoring means pasting back each value by hand, and CI cannot verify the backup. `.gitignore` still blocks the plaintext `host_vars`, `*.key` and `*.pem`, and the plaintext files of the secrets directory do not enter the repository either.
* **Encrypt and decrypt only on the Mac; the host and CI have no vault password** (D3, D10): `make secrets-backup` reads the secret files on the host over ssh with `sudo -n`, encrypts them on the Mac, and opens a branch and commits only when the content changed; `make secrets-restore` decrypts on the Mac and writes to the host over ssh. Deployments (`deploy-site`, `deploy-shared`, `deploy-<service>`, `deploy-runner`) do not read the encrypted files. "Export automatically on the host at the end of a deployment" was not chosen: the host would need the vault password to encrypt.
* **The PAT separately in `ci-runner.vault`** (D11): `make secrets-backup` reads the secret files on the host, and the host has no plaintext PAT file, so keeping both in one file would mean preserving the existing PAT in the file on every export; restore's "stop on an unrecognized extra key" and "the key count after decryption must match" would also have to change. Both files use the same vault password. The runner is deployed only on the production host, so only the production environment has a `ci-runner.vault`.
* **The PAT is decrypted on the Mac and sent to the host over ssh's stdin** (D12): `deploy_runner.yml` still reads it from the environment variables `CI_LISTENER_PAT` and `CI_PROBE_PAT`. "Let `deploy_runner.yml` read stdin directly" was not chosen: it changes the playbook's interface. "Let the host decrypt it" was not chosen: it reverses D3.
* **Keeping the vault password** (D4): one shared password, kept in a password manager, from which each administrator takes it. An ansible-vault file can be decrypted with only one password (vault-id allows several keys, but one ciphertext still matches one key), so one key per person is impossible; "print it and keep it in a safe" makes looking up values inconvenient. When the encrypted files are first created, the password is at least 20 characters: ciphertext in the git history cannot be taken back, the ansible vault format uses a fixed 10000 rounds of PBKDF2, and a short password can be brute-forced offline.

### Consequences

* Good: when the host's disk fails, `make secrets-restore` writes these values to the new host, and the new cluster reuses the same credentials; administrators with the vault password look up values with `make secrets-show` on the Mac, without logging in to the host.
* Good: `make ci-pat-deploy` takes the PAT from the encrypted file, so the deployer pastes no PAT and the Mac no longer needs a plaintext PAT file; rotating the PAT is a fixed procedure in the runbook.
* Good: people without the vault password (including CI and anyone with only read access to the repository) see only ciphertext, not even the key names; hygiene-check can block a plaintext version of an encrypted file without the password.
* Bad: **old ciphertext in the git history can always be decrypted with the old password.** If the vault password leaks, or an administrator who knows it leaves, `ansible-vault rekey` only protects later versions, and these values must be treated as leaked. Changing them waits for a separate rotation process; until then this is an accepted risk. The PAT can be revoked on GitHub, after which the PAT in the old ciphertext is useless.
* Bad: with the wrong `ENV` (for example `ENV=<staging>` while connected to the production host), a restore writes another environment's values. Existing files are not overwritten, and while the Secrets exist a deployment stops at "content differs from these Secrets in the cluster"; **when both the secrets directory and the Secrets are gone, nothing stops it, and the deployment creates the Secrets from the other environment's values.** This risk is accepted.
* Bad: the PAT still exists on the host as the environment variables `CI_LISTENER_PAT` and `CI_PROBE_PAT` of the `make deploy-runner` and `ansible-playbook` processes started by that ssh session, and disappears when the deployment ends. This is the only exception to "values do not enter environment variables": the host has no vault password, so the Mac must decrypt and send the plaintext, and the existing interface of `deploy_runner.yml` is these two environment variables.
* Bad: with whole-file encryption, a diff does not show which value changed; when two administrators export separately, `secrets.vault` conflicts, and the fix is to rerun the export on the latest `dev` instead of merging ciphertext by hand.
* Bad: after the first deployment of a brand-new host, someone must remember to run `make secrets-backup` on the Mac; the deployment itself gives no reminder.
* Bad: PostgreSQL's data and SeaweedFS's objects are not in the repository, so when the whole disk fails, the restored passwords belong to a brand-new, empty database and bucket.

### Confirmation

* `make hygiene-check`: the first line of every git-tracked `inventories/*/secrets.vault` and `inventories/*/ci-runner.vault` is the vault header; no file has the same name as the secrets directory; tokens starting with `github_pat_` and `gh[pousr]_` are all blocked.
* `tests/test_secrets_guards.py`: the deployment playbooks, roles and `ansible.cfg` do not reference the encrypted files or the source of the vault password, and the CI workflows do not reference the vault password; the first line of every encrypted file in the repository is the vault header.
* `tests/test_secrets_vault.py`, `tests/test_secrets_restore.py`, `tests/test_ci_pat_vault.py`: with a fake vault password and fake values, they verify export, restore, lookup, storing the PAT and deploying the runner, and search child processes' argv, environment variables and files to confirm that no value leaks.

## Pros and Cons of the Options

### ansible-vault format, encrypted and decrypted on the Mac with VaultLib

* Good: no extra tool to package; one run asks for the password only once, and a typo does not silently change the password; the old file can be decrypted and compared first, and no branch is opened when nothing changed.
* Bad: we have to write a Python tool ourselves; ansible-core 2.22 needs Python 3.13 or later, unlike the project's 3.12, so the `Makefile` uses `uv run --no-project` to select it.

### ansible-vault format, calling the CLI with `--ask-vault-pass` every time

* Good: no code to write.
* Bad: one export asks for the password 3 times; `encrypt` accepts two entries that match each other but differ from the real password, silently switching the file to a new password.

### sops plus age, encrypting value by value

* Good: encrypting needs only the public key, so each person can have their own key; with value-by-value encryption, a diff shows which key changed.
* Bad: two more binaries, sops and age, to package; when encryption only happens on the Mac, the benefit of "only the public key on the host" does not apply.

### Not in the repository, kept in a password manager

* Good: the git history contains no ciphertext at all.
* Bad: restoring means pasting back each value by hand; CI cannot verify that the backup exists or that it is ciphertext.

### The PAT in the same `secrets.vault` as the secrets directory's values

* Good: only one encrypted file.
* Bad: the host has no plaintext PAT file at export time, so the PAT in the old file has to be preserved; restore's key count check and "stop on an unrecognized extra key" would both have to change.

## More Information

* Requirements and acceptance criteria: the original repository's PRD `2026-12-09-encrypted-secrets-backup`.
* Current-state spec: the original repository's `shared-components.md`, section "Encrypted backup of the secrets directory" (not carried over); for the PAT's current state, see where the GitHub credentials are kept in [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md).
* Procedures: the original repository's deployment runbook, section "Moving or troubleshooting the secrets directory" (not carried over); for the PAT, see the token rotation steps in [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md).
* The "secrets never enter version control" rule that this reverses was written in the README and `.rulesync/rules/overview.md`, with no corresponding ADR. The Alloy decision for the original repository's #61 takes a later number.
