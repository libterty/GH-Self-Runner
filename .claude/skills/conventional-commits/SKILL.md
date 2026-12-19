---
name: conventional-commits
description: >-
  Use when writing a commit message, deciding how to split commits, or running
  git commit. The format is a short form of Conventional Commits. PR titles and
  descriptions use generate-pr-message; the change list of a release uses
  change-summary.
---
# Commit conventions

## Format

```
<type>(<scope>): <subject>

<body>
```

- **type**: pick one from the table below.
- **scope**: the affected module, service or doc area, for example `api`, `auth`, `prd`, `spec`, `ci`. Leave it out when the change spans the whole repository.
- **subject**: English, imperative, lowercase first letter, no trailing period, at most 50 characters. Say clearly what was done.
- **body**: optional, in English. Say **why** (the cause, the trade-off, the decision it follows); do not restate the subject.

| type | When |
|---|---|
| `feat` | New feature, new observable behavior |
| `fix` | Bug fix |
| `docs` | Docs only |
| `refactor` | Code change with the same external behavior |
| `test` | Adding or changing tests only |
| `perf` | Performance improvement, same behavior |
| `ci` | CI configuration and workflows |
| `chore` | Build, tools, dependencies and other upkeep |
| `style` | Formatting only, no logic change |

Example:

```
fix(auth): reject tokens without an exp claim

Tokens without exp never expired, so a leaked token stayed valid forever.
The issuer always sets exp, so rejecting missing values breaks no caller.
```

## How to split

- One commit is one logically complete change that can be understood on its own. Keep unrelated changes apart.
- A few closely related docs from one discussion (for example a set of ADRs) can share a commit. Changes across topics are split, for example code logic and CI configuration.
- Someone reading only `git log --oneline` should be able to guess what each commit touched.

## Before committing

1. Look at `git status`, `git diff` and `git log --oneline -10` together to see what changed and how existing messages are written.
2. Confirm the git author is right: `git config user.email`. If the project has a rule for the author email (written in CLAUDE.md) and it does not match, do not commit; remind the user to set it first.
3. **Stage explicit paths; do not use `git add -A` or `git add .`** (except for the first commit initialized from a template, when the working tree holds only the template's files). The working tree often has unrelated or sourceless files (for example someone's local skills); bringing them in turns CI red or leaks things that must not be committed. Check `git status --short` afterwards.
   After `git mv`, do not `git add` the old path: that makes the whole `git add` fail and add nothing; when the commit is chained with `;`, it records only the rename with the old contents. Check `git diff --cached --stat` before committing.
4. Run `make check` without a pipe (the reason is in `.rulesync/rules/working-agreements.md#running-commands`).
5. Pass the commit message with a heredoc so multi-line formatting survives:

   ```bash
   git commit -m "$(cat <<'EOF'
   docs(adr): record the decision to queue audit writes

   Writing audit rows inline added a database round trip to every request.
   EOF
   )"
   ```

6. After committing, check `git show --stat HEAD` to confirm only your files are in it, especially under `.claude/` and `.cursor/`.

## Do not

- Do not commit unless the user asked. Before committing, describe the scope and reason of the change in words.
- Do not `--amend` or skip hooks with `--no-verify` unless the user asked. When a hook fails, fix the problem and commit again.
- Do not commit directly to `main`; open a PR from a feature branch.
