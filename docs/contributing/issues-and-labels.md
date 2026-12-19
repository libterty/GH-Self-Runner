**English** | [繁體中文](./issues-and-labels.zh-TW.md)

# Issues and labels

This page is for anyone who opens or triages issues in `libterty/GH-Self-Runner`, AI agents included: which template to use, how much to write in each field, and which labels to apply.

## Before you open an issue

- Ask questions and float open-ended ideas in [Discussions](https://github.com/libterty/GH-Self-Runner/discussions), not in an issue.
- **Do not open a public issue for a security problem.** Report it privately through the "Report a security vulnerability" link in the issue chooser; see [`SECURITY.md`](../../SECURITY.md).
- Search the existing issues first. Every template asks you to confirm that it is not a duplicate.

## Pick a template

Blank issues are turned off in [`.github/ISSUE_TEMPLATE/config.yml`](../../.github/ISSUE_TEMPLATE/config.yml). There are three templates:

| Template | Use it when | Label it applies |
|---|---|---|
| Bug report | The behavior differs from [`docs/spec/`](../spec/) or from what the docs say to expect | `bug` |
| Feature request | You want new behavior or a new capability | `feature` |
| Maintenance | The work changes no behavior users can observe: performance, refactor, CI, dependencies, tooling, docs only or agent rules | `maintenance` |

- **Behavior the spec does not cover is not a bug.** If you want it to work differently, open a feature request.
- A performance change that alters what served repositories can see, such as how slots are shared or the scale set names, is a feature: it goes through a PRD.
- **One issue tracks one PRD.** When a PRD is split into several pull requests, all of them link back to the same issue.
- `gh issue create` does not apply a template. Write the body with the template's fields yourself and add the label with `--label`.

## How much to write in each field

**Bug report**

- **What happened** and **Expected behavior**: when the spec covers it, link the section, for example `docs/spec/ci-runner.md#per-repository-cap`.
- **Steps to reproduce**: numbered steps. If you cannot reproduce it, say how often it happens and what you were doing at the time.
- **Environment** and **Versions** are required. The environment is `local` (the OrbStack machine on a Mac), a production host, or something else. The versions are the GH-Self-Runner commit and the first line of `ansible --version` and `k3s --version`. The same bug can behave differently in another environment: OrbStack's kernel has no AppArmor and no PSI, and a production host may have both.
- **Command you ran**: the full command with its arguments, for example `make deploy-site ENV=local ANSIBLE_ARGS=-v`.
- **Error messages and logs**: before pasting, redact keys, tokens, PATs, passwords, host addresses and personal data such as email addresses. The template makes you confirm this.

**Feature request**

- **Problem**: who runs into what, and what happens if nothing changes. An issue that names only a solution leaves nobody able to judge later whether it is worth doing or whether it was solved.
- **Proposal**: the behavior you want, including what is out of scope when it could be confused with this.
- **Additional context**: write issues in other repositories as `<owner>/<repo>#N`, so GitHub links them.
- **PRD (maintainers)**: a link to the PRD under `docs/prd/`. While the PRD is still on a branch, link the file on that branch and name the branch in the body.

**Maintenance**

- **Why**: what is hard to change, slow, error-prone or about to expire. For performance, give the current numbers and how you measured them, or mark them as an estimate.
- **Scope**: what will change, and what explicitly will not.
- **Done when**: how to tell it is finished. For a refactor, name the tests that lock in the current behavior.

## Labels

Use only labels that already exist in the repository; **do not create new ones.** If you need one, propose it in the issue and a maintainer creates it.

| Label | On | When |
|---|---|---|
| `bug` | Issue, PR | Behavior differs from the spec. Applied by the Bug report template |
| `feature` | Issue, PR | New behavior, or the implementation of a PRD. Applied by the Feature request template |
| `maintenance` | Issue, PR | Work that changes no observable behavior. Applied by the Maintenance template |
| `documentation` | Issue, PR | Docs only, no behavior change. Applied by hand |
| `dependencies` | PR | A dependency update. Dependabot applies it together with one of the next three |
| `go`, `python`, `github-actions` | PR | The ecosystem a dependency update touches (Go modules in `ci-scheduler/`, the uv lock file, the workflow actions) |
| `question` | Issue | Someone has to answer before work can continue. Close it once answered |
| `duplicate` | Issue | The same as another issue. Comment with the other issue's number, then close |
| `wontfix`, `invalid` | Issue | Decided against, or not valid. Comment with the reason, then close |
| `help wanted`, `good first issue` | Issue | Looking for someone to take it, or suitable for a newcomer |
| `stack:<name>` | PR | Every pull request of one stack. Created once per stack; see [`stacked-prs.md`](./stacked-prs.md) |

- **Every issue has at least one type label**: `bug`, `feature`, `maintenance`, `documentation` or `question`.
- The type label follows the commit type of the change:

  | Commit type | Label |
  |---|---|
  | `feat` | `feature` |
  | `fix` | `bug` |
  | `perf`, `refactor`, `chore`, `ci`, `build`, `test`, `style` | `maintenance` |
  | `docs` | `documentation` |

- AI agents pick the label from these tables without asking. If none fits, apply none and say so in the report.
