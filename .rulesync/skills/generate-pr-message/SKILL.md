---
name: generate-pr-message
description: >-
  Produce the title and description of one PR. Use when the user says "write the PR description", "open a PR" or
  "PR title", or when you are about to open a PR with gh pr create.
  The change list of a release and summaries of several PRs use change-summary; commit messages use
  conventional-commits.
---

# PR title and description

## 1. Gather the facts

**First settle the PR's base**: a normal feature PR's base is `main`, but a stacked PR's base is the branch below it, so do not assume `main`.

```bash
git branch --show-current
gh pr view --json baseRefName --jq .baseRefName 2>/dev/null   # if the PR is already open
```

Use the starting commit if the user gave one; otherwise use the base branch:

```bash
BASE=origin/main   # or the commit the user gave, or the branch below in the stack
git fetch origin
git log --oneline "$BASE"..HEAD
git diff --stat "$BASE"...HEAD
git diff "$BASE"...HEAD
```

Use the full diff only for analysis; do not paste it.

## 2. Title

```
<type>(<scope>): <subject>
```

When the project has a ticket system, put the ticket first: `<ticket>: <type>(<scope>): <subject>`. Find the ticket in the branch name or commit messages; if you cannot find it, ask once, and never invent one. A project without a ticket system gets no ticket, and you do not ask.

- type and scope follow `conventional-commits`.
- English, imperative, no trailing period.

## 3. Description

Fill in the fields of `.github/pull_request_template.md`, in English.

- **The first line says in one sentence what this PR does.** For a complex change, add what the reviewer needs after it: why it was done this way, the trade-offs, and what was left out.
- Under How verified, write only the commands you actually ran and their results. For things only a deployment can verify (permissions, external services, cold start), say whether they were verified.
- When the evidence is long (test output, evaluation numbers, screenshots), the description gives only the conclusion and the full evidence goes into a separate PR comment.
- Deployment notes cover migrations, configuration or environment variable changes, external contract changes and deployment order. Write "None" when there are none.
- Tick the template's checkboxes only for what was actually done.
- No emoji. Do not state uncertain things as facts; the diff is the source of truth.

## 4. Output

Show the user the title and description first, and after they confirm, open it with `gh pr create --base <base> --title ... --body-file ...`. For a stacked PR, also follow `docs/contributing/stacked-prs.md` for the labels and linking the stack.
