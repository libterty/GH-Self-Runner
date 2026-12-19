**English** | [繁體中文](./CONTRIBUTING.zh-TW.md)

# Contributing

Thanks for helping with GH-Self-Runner. This page is the short version; the details are in [`docs/contributing/`](docs/contributing/development.md).

## Ways to contribute

- **Questions and ideas:** start a thread in [Discussions](https://github.com/libterty/GH-Self-Runner/discussions). Do not open an issue for an open-ended question.
- **Bugs, feature requests and maintenance:** open an issue with one of the templates. Labels and how issues link to pull requests are in [`docs/contributing/issues-and-labels.md`](docs/contributing/issues-and-labels.md).
- **Code and docs:** open a pull request against `main`. For anything larger than a small fix, open an issue first so the approach can be agreed before you write it.

## Set up

Check the tools, then install the dependencies and turn on the pre-commit hook:

```bash
make doctor    # lists each tool as [ok] or [missing]; installs nothing
make install   # uv sync --locked, and sets core.hooksPath to .githooks/
```

The tools needed and why are in [`docs/contributing/development.md#set-up`](docs/contributing/development.md#set-up).

## Run the checks

Run this at the repository root before every commit:

```bash
make check
```

It runs ruff, pytest, hygiene-check, shellcheck, the Go checks for `ci-scheduler/`, rulesync-check, docs-check and ansible-check.

CI runs the same checks on GitHub-hosted runners, but on a pull request it runs only the jobs for the paths you touched (`test` and `hygiene` always run). A draft pull request runs nothing until it is marked ready for review. So run `make check` locally anyway. Details are in [`docs/contributing/development.md#run-the-checks`](docs/contributing/development.md#run-the-checks).

## Branches and commits

- `main` is the only branch. Start a feature branch from `main` and open the pull request against `main`; it is merged with squash merge.
- Commits and pull request titles use Conventional Commits, in English and the imperative mood: `<type>(<scope>): <subject>`.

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

Scope, subject and body rules are in [`docs/contributing/development.md#write-commits`](docs/contributing/development.md#write-commits).

## Docs

English is the canonical text. Each page has a Traditional Chinese translation next to it (`*.zh-TW.md`), and both are changed in the same pull request; `make docs-check` fails when only one side changes. See [`docs/contributing/documentation.md`](docs/contributing/documentation.md).

## New features

A new feature or a change in observable behavior goes PRD → spec → implement → align spec. A decision that is hard to reverse and had real alternatives also gets an ADR. Bug fixes, refactors and docs-only changes take a shorter path. See [`docs/contributing/development.md#pick-the-path-for-your-change`](docs/contributing/development.md#pick-the-path-for-your-change).

## Testing on a real host

Unit tests mock the GitHub API and the cluster, so permissions, network policy and cold start only show up on a real deployment. Outside contributors have no shared pool to test on. List what needs a real host under Deployment notes in the pull request; a maintainer verifies it on `local`.

## Pull requests

- Fill in the [pull request template](.github/pull_request_template.md): Related, What changed, How verified and Deployment notes.
- Under How verified, write only the commands you ran and their results, and tick only the boxes for what you did.
- Never commit secrets, encrypted or not.
- Keep one pull request to one change. A feature split into several pull requests follows [`docs/contributing/stacked-prs.md`](docs/contributing/stacked-prs.md).

## Security

Do not report a vulnerability in a public issue, pull request or discussion. Follow [`SECURITY.md`](SECURITY.md).

## Agent instructions

`AGENTS.md`, `CLAUDE.md` and the files under `.agents/`, `.claude/` and `.cursor/` are generated from `.rulesync/`. Change the source and run `make rulesync`; do not edit the generated files.

## Code of conduct

Everyone taking part follows the [Code of Conduct](CODE_OF_CONDUCT.md).
