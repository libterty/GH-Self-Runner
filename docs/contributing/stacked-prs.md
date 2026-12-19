**English** | [繁體中文](./stacked-prs.zh-TW.md)

# Stacked pull requests

For: a developer splitting one feature into several pull requests that build on each other, using `git` and `gh`.

When to read this: a feature is large enough to split into pull requests that are reviewed in order (for example PRD, spec, implementation, align spec), or the one below was just merged and the next one has to move onto `main`.

The examples use a stack named `per-repo-cap` with four pull requests, #101 to #104. The whole flow:

| Step | What to do | Details |
|---|---|---|
| 1 | Order the branches from the bottom up: the bottom one's base is `main`, every other one's base is the branch below it | [Order the branches and bases](#order-the-branches-and-bases) |
| 2 | Start each branch from the one below and open its pull request with that branch as the base | [Create the branches and pull requests](#create-the-branches-and-pull-requests) |
| 3 | Link the pull requests into a GitHub stack with `gh stack link`, passing pull request numbers, not branch names | [Link them as a GitHub stack](#link-them-as-a-github-stack) |
| 4 | Put the same `stack:<name>` label on all of them, so the pull request list can filter the stack | [Label the stack](#label-the-stack) |
| 5 | Merge from the bottom up; after each merge, point the next one at `main` and rebase it | [Merge from the bottom up](#merge-from-the-bottom-up) |

---

## Order the branches and bases

Order them from the bottom up: the bottom one's base is `main`, and every other one's base is the branch below it. A common split is PRD, spec, implementation, align spec:

| PR | Branch | Base | Content |
|---|---|---|---|
| #101 | `docs/per-repo-cap-prd` | `main` | PRD |
| #102 | `docs/per-repo-cap-spec` | `docs/per-repo-cap-prd` | Spec changes from `prd-to-spec` |
| #103 | `feat/per-repo-cap` | `docs/per-repo-cap-spec` | Implementation and tests |
| #104 | `docs/per-repo-cap-align-spec` | `feat/per-repo-cap` | `align-spec` wrap-up |

Aligning the spec can also go into the implementation pull request instead of a separate one.

---

## Create the branches and pull requests

Start each branch from the branch below it, and set the pull request's base to that branch.

1. Start the new branch from the one below (#102 as the example):

   ```bash
   git fetch origin
   git switch -c docs/per-repo-cap-spec origin/docs/per-repo-cap-prd
   ```

2. After you change, commit and push, open the pull request with the branch below as its base:

   ```bash
   gh pr create --draft --base docs/per-repo-cap-prd
   ```

   A draft pull request runs no CI (every job is skipped). To see one pull request's CI, mark it ready: `gh pr ready <N>`.

3. Start the next branch from this one, and so on.

Each pull request has its own Conventional Commits title. Link all of them to the same issue under Related.

When you are done, check each base:

```bash
for n in 101 102 103 104; do gh pr view $n --json number,baseRefName,headRefName,isDraft --jq '[.number,.baseRefName,.headRefName,.isDraft]|@tsv'; done
```

Only the bottom one has `main` as its base.

---

## Link them as a GitHub stack

A GitHub stack shows each pull request's position in the stack. Use the official `gh-stack` extension:

1. Install it (once per machine):

   ```bash
   gh extension install github/gh-stack
   ```

2. Pass the pull request numbers from the bottom up; `--base` is the branch the bottom one merges into:

   ```bash
   gh stack link --base main 101 102 103 104
   ```

**Pass pull request numbers, not branch names.** A branch name makes it push that branch first, and if the branch has no pull request yet, it opens a new one.

Do not add `--open`: it marks every pull request in the stack as ready for review.

When it is done, every base is unchanged and the pull request list shows each position (for example `4/4`). The list does not show which pull requests belong together; to filter them, label the stack.

---

## Label the stack

1. Create the label (once per stack):

   ```bash
   gh label create "stack:per-repo-cap" --color 5319e7 --description "Stacked PRs for the per-repository cap (#101 to #104)"
   ```

2. Put it on each pull request:

   ```bash
   for n in 101 102 103 104; do gh pr edit $n --add-label "stack:per-repo-cap"; done
   ```

3. Confirm the filter works:

   ```bash
   gh pr list --search 'is:pr is:open label:stack:per-repo-cap' --json number --jq '.[].number'
   ```

   It should print exactly these four numbers.

The label does not follow the stack. When you add a pull request later, label it yourself.

---

## Merge from the bottom up

Feature pull requests are squash-merged into `main`. After the one below is merged, the branch above still carries the original commits of the one below, so it has to be replayed onto `main`:

1. Before merging, record the current SHA of the bottom branch (#101). Once the branch is deleted, by hand or by GitHub's "delete branch on merge", you can no longer get it:

   ```bash
   git fetch origin
   OLD_BASE=$(git rev-parse origin/docs/per-repo-cap-prd)
   ```

2. Merge #101.

3. Change #102's base to `main` (GitHub may already have done it; running it again does no harm), then replay it onto `main`:

   ```bash
   gh pr edit 102 --base main
   git fetch origin
   git switch docs/per-repo-cap-spec
   git rebase --onto origin/main "${OLD_BASE}"
   git push --force-with-lease
   ```

   Change the base before you push, so the CI that follows runs against `main`. While #102 is still a draft, this push runs no CI; it runs when you mark it ready in the next step.

4. If #102 is still a draft, mark it ready to trigger one full CI run. Merge it once `ci-ok` is green, then repeat upward:

   ```bash
   gh pr ready 102
   gh pr checks 102 --watch
   ```

   Do not rerun a run left over from the draft: a rerun keeps the draft state, every job is skipped again, and it looks like a pass.

When this is done, each pull request's diff at merge time holds only its own changes. If you change the base to `main` without the rebase in step 3, the pull request shows changes that are already merged, and the squash may conflict.

This section is ordinary git and gh usage. It has not been checked step by step on a stack linked with `gh-stack`; if `gh-stack` offers its own rebase command, follow its documentation (not verified).
