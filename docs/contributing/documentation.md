**English** | [繁體中文](./documentation.zh-TW.md)

# Writing docs

This page is for anyone who adds or changes a page under `docs/`, a README, or `examples/consumer-workflows/README.md`: where each kind of doc goes, how the English page and its Traditional Chinese translation are kept in step, how to refer to a section, and which checks enforce it.

## Where each kind of doc goes

| Content | Where | Agent skill |
|---|---|---|
| What one change will do and what counts as done | [`docs/prd/`](../prd/) | `create-prd` |
| How the system works now | [`docs/spec/`](../spec/) | `prd-to-spec`, `align-spec` |
| Why a choice was made | [`docs/adr/`](../adr/) | `adr-madr` |
| Steps for a first setup | [`docs/getting-started/`](../getting-started/) | `runbook` |
| Steps for deploying, operating and fixing | [`docs/operations/`](../operations/) | `runbook` |
| How a part of the system works, and the domain terms | [`docs/concepts/`](../concepts/) | `runbook` |
| Development, release and collaboration conventions | [`docs/contributing/`](./) | `runbook` |
| Images used by the docs | [`docs/images/`](../images/) | |
| Results of one investigation, measurement or comparison | `docs/reports/`, kept local and not committed | `report` |

How to add a PRD, a spec or an ADR, and the formats the scripts enforce, are in the README of each directory: [`docs/prd/README.md`](../prd/README.md), [`docs/spec/README.md`](../spec/README.md) and [`docs/adr/README.md`](../adr/README.md).

- **When a doc and the code or configuration disagree, the code wins.** Fix the doc.
- Docs describe the current state. When a statement is no longer true, rewrite it. Do not keep the old text and add a correction above it: after a few rounds the page holds several contradicting statements, and whoever follows it literally does the wrong thing.
- PRDs and ADRs are historical records. File paths in them may no longer exist.
- When one decision is written in a PRD, a spec and an ADR, and the decision changes, reread every affected page from start to end. Searching for the old keyword misses sentences that say the same thing in other words.

## Keep both languages in step

The English page is the canonical text, and `page.zh-TW.md` next to it is its Traditional Chinese translation. Pairs are required for every `.md` under `docs/`, for `README.md` and `CONTRIBUTING.md` at the root, and for `examples/consumer-workflows/README.md`. These are exempt:

- `_template.md` files
- PRDs under `docs/prd/`, which are English only (the README and `playbook.md` there are pairs)
- `docs/reports/` and `docs/plans/`, which are not committed
- `LICENSE`, `CODE_OF_CONDUCT.md`, `SECURITY.md` and `MAINTAINERS.md`, which are English only
- `.github/` and the generated `AGENTS.md` and `CLAUDE.md`

Rules for each pair:

- The first line (after the frontmatter, if any) is the switch line. On the English page it is `**English** | [繁體中文](./page.zh-TW.md)`; on the zh-TW page it is `[English](./page.md) | **繁體中文**`.
- English pages link English pages; the switch line is the only exception. zh-TW pages link the `.zh-TW.md` page wherever one exists.
- Both pages have the same structure: the same number of headings at each level, the same number of fenced code blocks, the same image targets, the same planned tags, and the same frontmatter `status` and `date`.
- **Change both languages in the same change.** Editing one page without the other fails the check. Rename and delete the two files together.
- Write the English page first, then translate it sentence by sentence. Write the Chinese following the `zh-tw-natural-writing` skill.
- Images live in `docs/images/` and are shared by both languages, so the text inside an image is English. Translate the alt text.
- No emoji in written docs. For emphasis use bold, or start the sentence with "Note:" or "Key:".

During the migration to English, [`docs/.i18n-pending`](../.i18n-pending) lists the pages that have no English version yet. A listed page may miss one of its two files and may still be in Chinese, and it is not held to the sync rule. Once both files exist, remove its line; the check fails while a complete pair is still listed. While a page is on the list, English pages link its `.zh-TW.md` file.

## Refer to a section

Refer to a section by path and anchor, for example `docs/spec/ci-runner.md#resource-limits`. The anchor is GitHub's slug of the heading: lowercase, punctuation removed, spaces turned into `-`, Chinese characters kept, and `-1`, `-2` appended to repeated headings.

- In code, comments, tests and English pages, use the English page and its anchor. zh-TW pages link the `.zh-TW.md` page and its own anchor.
- Do not put a planned tag or anything else that changes later in a heading: the anchor would change with it.
- Renaming a heading changes its anchor. Update every reference in the same change; `make docs-check` and `tests/test_doc_references.py` report the ones that break.
- Pages that are still on the transition list are referred to the old way: the path of the `.zh-TW.md` page followed by its heading in corner brackets (〈〉). These references are replaced by anchors as each page gets its English version.

## Check your changes

```bash
make docs-check DOCS_BASE=origin/main
```

| Check | What it does |
|---|---|
| `scripts/docs-governance-prd.sh check` | PRD file-name lock against the base, format of each PRD in progress, English only, dashboard is current |
| `scripts/docs-governance-spec.sh check` | Each planned tag names a PRD that exists and is not withdrawn, no tag of an implemented PRD is left, dashboard is current |
| `scripts/docs-governance-adr.sh check` | No existing ADR deleted or renamed since the base, file names, contiguous numbers, required frontmatter, index is current |
| `python3 scripts/docs_i18n.py links` | Every relative link and image target exists, including `#anchors` |
| `python3 scripts/docs_i18n.py check` | Pairs exist, switch lines, link rules, matching structure, and both languages changed together |

Without `DOCS_BASE`, the sync check looks only at your uncommitted changes; with it, the checks cover the whole branch, which is what CI does. The pre-commit hook that `make install` turns on runs the governance scripts and the bilingual check on what you staged; the link check runs only in `make docs-check`. The hook also regenerates the PRD, spec and ADR dashboards and adds them to the commit, so do not edit the dashboards by hand. When it removes the planned tags of an implemented PRD, it lists the changed files and stops the commit so you can review and `git add` them.
