**English** | [繁體中文](./development.zh-TW.md)

# Development workflow

This page is for anyone who changes code, configuration or docs in this repository: how to set up, which path a change takes, what to run before you commit, and how to write commits and pull requests. Releasing is in [`release.md`](./release.md), splitting one feature into several pull requests is in [`stacked-prs.md`](./stacked-prs.md), and writing docs is in [`documentation.md`](./documentation.md).

## Set up

1. Check the tools:

   ```bash
   make doctor
   ```

   Each tool is listed as `[ok]` or `[missing]`, with the install command for anything missing; nothing is installed. Development needs git, uv, helm, shellcheck, Go, Node.js (rulesync runs through `npx`) and docker with buildx. The docker daemon must be running, or the Alloy validation tests fail. Bundling and deploying also need skopeo, python3 and OrbStack (for the `local` environment). Ansible runs at the version pinned in the `Makefile` through `uvx`, so do not install it yourself.

2. Install the dependencies and turn on the pre-commit hook:

   ```bash
   make install
   ```

   This runs `uv sync --locked` and sets `core.hooksPath` to `.githooks/`. From then on, every commit that touches docs runs the docs governance and the bilingual check.

3. `make help` lists every target.

## Pick the path for your change

| Change | Path |
|---|---|
| New feature, or a change in behavior that users can observe | PRD → spec → implement → align spec, described below |
| Bug fix | Write a test or minimal reproduction that fails first, then fix it. If the spec is wrong, fix it in the same change |
| Refactor | External behavior stays the same. Confirm the existing tests cover what you touch; if they do not, add tests before you change anything |
| Docs only | Follow [`documentation.md`](./documentation.md). No PRD |

A bug is behavior that differs from [`docs/spec/`](../spec/). Behavior the spec does not cover is a feature request.

### Features: PRD, spec, implement, align spec

1. `create-prd`: write the requirements in [`docs/prd/`](../prd/) with status `draft`. The requester confirms them, and the status becomes `confirmed`.
2. `prd-to-spec`: write the confirmed behavior into [`docs/spec/`](../spec/), one file per feature area. Behavior that is not built yet carries a `` `[planned: YYYY-MM-DD-slug]` `` tag.
3. Implement, test and verify.
4. `align-spec`: compare the implementation with the spec and remove the tags of what is done. Where they differ, the implementation wins and the spec is fixed. The PRD becomes `implemented` and moves into `docs/prd/__ARCHIVED__/` with `git mv`.

The names in code font are agent skills under `.rulesync/skills/`. Without an agent, follow [`docs/prd/README.md`](../prd/README.md) and [`docs/spec/README.md`](../spec/README.md). A decision that is hard to reverse and had real alternatives also gets an ADR; see [`docs/adr/README.md`](../adr/README.md).

### Changes that tests cannot verify

Unit tests mock the GitHub API and the cluster, so permissions, network policy, cold start and real GitHub behavior only show up on a real deployment. When a change touches these, deploy it to `local` (the OrbStack machine on a Mac) and send a real request before you call it done.

**A manual check with your own CLI login can pass when the service would fail.** Your account is usually an administrator; the listener and the reconcile job each use their own PAT. A CLI check proves the settings are right, not that the service is allowed to make the call.

Outside contributors have no shared pool to test on. List what needs a real host under Deployment notes in the pull request; a maintainer verifies it on `local`.

## Run the checks

Run this at the repository root before every commit:

```bash
make check
```

It runs `format-check` (ruff lint and format), `test` (pytest), `hygiene-check` (keys and credentials in tracked files), `shellcheck`, `go-check` (gofmt, go vet and go test for `ci-scheduler/`), `rulesync-check`, `docs-check` and `ansible-check`. The run passes when it ends without a failure. `make format` fixes what ruff can fix by itself.

To check docs against the whole branch instead of only your working tree, pass the base: `make docs-check DOCS_BASE=origin/main`. CI does the same with the pull request's base.

CI ([`.github/workflows/ci.yml`](../../.github/workflows/ci.yml)) runs the same checks, always on GitHub-hosted `ubuntu-latest` and never on the shared pool: pull requests from forks trigger it, and this repository's CI has to keep working while the pool is broken.

- On a pull request, only the jobs for the paths it touched run; `test` and `hygiene` always run. A push to `main` runs everything.
- A draft pull request runs no jobs. Marking it ready for review triggers one full run.
- The only required check is `ci-ok`, which aggregates the other jobs.

A second workflow, [`.github/workflows/compatibility.yml`](../../.github/workflows/compatibility.yml), deploys for real. It runs on pull requests that change roles, inventories, images, `ci-scheduler/`, scripts, playbooks, the `Makefile` or `ansible.cfg`, and on pushes to `main`:

- `linux` (about 10 minutes): a GitHub-hosted `ubuntu-24.04` runner deploys k3s and the observability stack to itself from scratch (`inventories/ci/`), deploys both again and fails unless the second run reports `changed=0`, checks every `monitoring` Pod is `Ready` and `Guaranteed`, and dry-runs the shared pool without a PAT. The job summary records the kernel, AppArmor, cgroup, CPU, memory and free disk.
- `macos` (about 4 minutes): `make test` the way a Mac without docker runs it, then `make ansible-check`.

It uses no secret and never registers anything on GitHub. It is not a required check yet; read its result before merging a change to a role.

Run `make check` locally anyway. CI runs only the parts you touched, and it runs against the base as of the last push, so two pull requests that are green on their own can still break `main` together. After a merge, look at the CI run on `main`.

## Branches and merging

- `main` is the only long-lived branch. There is no `dev` branch and no release pull request.
- Start a feature branch from `main`, named after the commit type, for example `feat/…`, `fix/…` or `docs/…`. Open the pull request against `main`; it is merged with **squash merge**.
- Do not push to `main` directly.
- A release is a tag on `main`; see [`release.md`](./release.md).
- A feature split into several pull requests uses stacked pull requests, where each base is the branch below; see [`stacked-prs.md`](./stacked-prs.md).

Before merging a long-lived branch, merge `main` into it and check what git does not report as a conflict, because the two sides changed different files or different rows of one table:

| What | What goes wrong | How to check |
|---|---|---|
| ADR numbers | Both sides add an ADR with the same number | `ls docs/adr` and compare the highest number |
| Index tables (the doc map in `.rulesync/rules/overview.md`, the tables in each `README.md`) | A row added on one side is overwritten by the other side's version | Count the rows with `grep -c` after the merge and compare with the sum of both sides |

## Write commits

Commits use a short form of [Conventional Commits](https://www.conventionalcommits.org/):

```text
<type>(<scope>): <subject>

<body>
```

| type | When |
|---|---|
| `feat` | New feature or new observable behavior |
| `fix` | Bug fix |
| `docs` | Docs only |
| `refactor` | Code change with the same external behavior |
| `test` | Tests only |
| `perf` | Performance improvement, same behavior |
| `ci` | CI configuration and workflows |
| `chore` | Build, tools, dependencies and other upkeep |
| `style` | Formatting only, no logic change |

- **scope** is the module or doc area, for example `runner`, `reconcile`, `spec` or `ci`. Leave it out when the change spans the whole repository.
- **subject** is English, imperative, lowercase, without a trailing period, and at most 50 characters.
- **body** is optional and says **why**: the cause, the trade-off, the decision it follows. Do not restate the subject.
- One commit is one complete change that makes sense on its own.
- Stage explicit paths. Do not use `git add -A` or `git add .`: the working tree often holds files that must not be committed.
- Do not skip the hook with `--no-verify`. If it fails, fix the problem and commit again.

**Never commit secrets, encrypted or not.** The repository is public, and a public encrypted file can be brute-forced offline. The real inventory values (`hosts.yml`, `host_vars/<host>.yml`) and `inventories/<env>/ci-runner.vault` stay out of git; only the example files are committed. `make hygiene-check` scans for keys and credentials, but it cannot recognize everything.

## Open a pull request

- The title uses the commit format: `<type>(<scope>): <subject>`.
- The description follows [`.github/pull_request_template.md`](../../.github/pull_request_template.md): Related, What changed, How verified and Deployment notes. Start What changed with one sentence on what the pull request does. Under How verified, write only the commands you ran and their results. Tick only the boxes for what you did.
- Deployment notes cover host path changes, new required inventory values, which playbook to rerun after the merge, and whether values read by served repositories changed (scale set names, runner Pod environment variables, templates under `examples/consumer-workflows/`). Write "None" when there are none.
- Report the CI result of the latest push, not an earlier one.
- Labels and issue links are in [`issues-and-labels.md`](./issues-and-labels.md).

## Change the agent rules and skills

`.rulesync/` is the only source of the agent instructions. `CLAUDE.md`, `AGENTS.md`, `.agents/`, `.claude/` and `.cursor/` are generated from it:

```bash
make rulesync
```

Commit the generated files together with the source. Editing a generated file directly is overwritten on the next run and fails `make rulesync-check`. rulesync also deletes skills in `.claude/skills/` that have no source, so keep personal skills in `~/.claude/skills/`.
