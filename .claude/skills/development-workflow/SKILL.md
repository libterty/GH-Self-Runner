---
name: development-workflow
description: >-
  The development flow from taking a task to opening a PR, and the definition of
  done: which path each kind of change takes, what to ask first when
  requirements are unclear, which changes go behind a feature switch, which
  gates to pass before committing, how to run subagent reviews for large
  changes, and what to check before merging a branch. Use it when starting a
  feature, a bug fix or a refactor, or before reporting "done". For PRDs and
  specs see create-prd, prd-to-spec and align-spec; for commit and PR formats
  see conventional-commits and generate-pr-message.
---
# Development flow and definition of done

## Each kind of change takes its own path

| Change | Path |
|---|---|
| New feature, observable change in behavior | `create-prd`, then `prd-to-spec`, implement, then `align-spec` (see `CLAUDE.md#developing-a-new-feature`) |
| Bug fix | Write a failing test or minimal reproduction first, then fix it; if the spec is wrong, fix it in the same change |
| Refactor | External behavior stays the same; first confirm the existing tests cover what you will touch, and add tests before changing anything if they do not |
| Docs only | Follow the skill for that kind of doc; no PRD |

## What goes behind a feature switch and what takes effect on deploy

Before release, decide which kind each change is; the kind decides whether it needs a switch, acceptance first and someone's approval:

| Kind | Feature switch | Accepted on pre-production first | Stakeholder approval | When users see it |
|---|---|---|---|---|
| Fix to existing behavior (including performance, security updates and package upgrades with the same features) | No | Not always | No, but it goes on the release list | After deploy |
| New feature or feature change (a prompt or setting change that shifts a whole class of behavior counts too) | Yes, off by default | Yes | Yes | When the switch is turned on after approval |
| Data import that opens a feature to users | Controlled by that feature's switch | Yes | Yes | After approval |

- A switch holds back new behavior that is not approved yet. Do not put a bug fix behind a switch; that only adds a branch to maintain. A risky fix may get a switch that is **on by default** as a rollback, which is not about waiting for approval.
- The developer labels each item on the release list with its kind; if the other side thinks a "fix" actually changes behavior, it becomes a feature change.
- Who the stakeholders are and which environment is pre-production are written in `CLAUDE.md#environments-and-deployment`. A project without deployment environments has no such section and does not need this table.
- **When a PRD behind a switch counts as implemented**: the code is merged and the acceptance criteria were verified in an environment with the switch on. The switch still being off in production does not change this. When `align-spec` wraps up, the spec names the switch: its name, its default and the behavior when it is on. Turning the switch on in production later only means updating the default or the current-state description in the spec.

## Ask first when requirements are unclear

Before starting, if the PRD or spec is vague in any of these ways, ask the user instead of picking an assumption:

- **Error paths not defined**: what happens when an external service times out, disconnects or returns something unexpected?
- **Contract not agreed**: are the request and response fields, types and error format agreed with the caller?
- **Edge cases not written**: expected behavior when not signed in, without permission, when the resource does not exist, on duplicate submission, on concurrent changes.
- **Unclear whether to abstract**: when nobody can say whether another provider will be added, do not add a layer first; the threshold is in [Build only what the current requirement needs (YAGNI)](../software-engineering-principles/SKILL.md#build-only-what-the-current-requirement-needs-yagni).

Ask following `.rulesync/rules/working-agreements.md#communication`: for mutually exclusive options, offer choices with the recommended one marked, at most four questions at a time.

## While implementing

- Before changing anything, understand the part you will change: the related spec, the callers and the tests.
- Work in the main working tree so the user sees the diff in the IDE.
- One commit is one logically complete change; see `conventional-commits`.
- Ansible (roles, playbooks, templates) and Python tests follow `code-quality-standards`. When changing a role or playbook, first write a failing test in `tests/` (render the template, parse the YAML, evaluate the condition with jinja), then change the file; behavior the tests cannot pin down (permissions, cold start, network) is verified by deploying to `local` (the OrbStack machine on a Mac).

## Definition of done: before reporting "done"

1. **`make check` has run at the repository root**; the `check` target in the `Makefile` defines what each item runs. CI runs the same set, but do not wait for CI to find out. New code has tests.
2. **When permissions, SDK behavior, network or cold start are involved**, send one real request in a deployed environment; the reason is in `CLAUDE.md#levels-of-verification-confidence`. Deploying requires the code to be merged; see `.rulesync/rules/working-agreements.md#actions-that-need-approval-each-time`.
3. **Docs in step**: when behavior changes, update the spec; when operating steps change, update `docs/operations/`; new terms go into `docs/concepts/glossary.md`. Every English page change updates its `.zh-TW.md` page in the same change. When a design decision changes, reread every affected doc sentence by sentence instead of only grepping for the old keyword.
4. **Large changes get a subagent review**, described in the next section. Small fixes you check yourself.
5. **Report truthfully**: which verifications ran and their results; which did not run, and why.

## Reviewing large changes

For a feature or a large cross-module change, after implementing and before opening the PR:

1. Start 1 to 3 subagents, each looking at one non-overlapping aspect, for example behavioral equivalence, architecture and docs, or test quality. The number and the model follow what the user says at the time.
2. Each reviewer only reads and does not change anything, and reports with file and line, the failure scenario and its confidence.
3. Reviewers that run mutation tests each work in their own worktree, or they dirty each other's working tree.
4. After fixing, run the verification again, then open the PR.

Docs changes too: after writing with `create-prd`, `prd-to-spec` or `align-spec`, start one subagent to check that every row and acceptance criterion of the PRD is covered, that the writing rules are followed, and that no other doc was left unchanged.

## Opening the PR and merging

- The PR targets `main`; the title and description use `generate-pr-message`. When one feature is split into several stacked PRs, follow `docs/contributing/stacked-prs.md`.
- Report the CI status of the latest push.
- **CI on a PR runs against the base as of when it ran.** Two PRs that are green on their own can still break together, so look at CI on `main` once after merging.

### Before merging, check what collides silently

git does not report these conflicts, because the two sides changed different files or different rows of the same table:

| What | What goes wrong | How to check |
|---|---|---|
| ADR numbers | Both sides add the same number | `ls docs/adr` and compare the highest number |
| Index tables (the doc map in `.rulesync/rules/overview.md`, the tables in each `README.md`) | A row added on one side is overwritten by the other side's version | After the merge, count the rows with `grep -c` and compare with the sum of both sides |

A long-lived branch merges `main` first and then opens the PR; check both items again after that merge.
