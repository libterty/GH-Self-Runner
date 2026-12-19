---
name: create-prd
description: >-
  Turn an idea for a new feature into a standard PRD in docs/prd/ by asking
  questions. Use when the user says "create a PRD", "write the requirements", "I
  want to build a new feature", or wants to start a new feature that has no PRD
  yet. Bug fixes, refactors and doc-only changes need no PRD; once a PRD is
  confirmed and should go into the spec, use prd-to-spec.
---
# Creating a PRD

A PRD is **a change proposal**: what this change will do, what it will not do, and what counts as done. It does not describe the current system (that is `docs/spec/`) or record the reasons for decisions (that is `docs/adr/`). **PRDs are English only**; there is no `.zh-TW.md` translation, and the check rejects one.

Hold to three things while writing:

- **Do not fill gaps yourself.** Treat every system boundary and dependency the user did not mention as unknown, and ask.
- **Acceptance criteria are pass or fail.** Each one must be writable as a test assertion, with no adjectives.
- **The document is for looking things up.** One fact per sentence, no preamble; bold at most one keyword per paragraph so it can be scanned.

## Steps

1. **Ask about the requirements**: ask the seven questions in `docs/prd/playbook.md#1-requirements-discovery` in batches. Ask only 2–3 at a time, fewer than the working agreements' limit of four, because these questions are open-ended. Skip any question the user already answered at the start.
2. **Review the boundaries**: read `README.md` and the related files in `docs/spec/`, then follow up on the areas in `docs/prd/playbook.md#2-boundary-review`: error handling, upstream and downstream, permissions and data isolation, compatibility.
3. **Create the draft**: copy `docs/prd/_template.md` to `docs/prd/YYYY-MM-DD-<kebab-case>.md` (get the date with `date +%F`) and keep `status: "draft"`. Fill in each section following the template's comments: Background and goals, Non-goals, Requirements, Scope of change, Acceptance criteria, Open questions.
4. **Add boundary cases**: reread the Given-When-Then table and check that error paths, concurrency conflicts, repeated requests and missing permissions each have a row. Add the ones that are missing.
5. **Validate**:

   ```bash
   bash scripts/docs-governance-prd.sh validate docs/prd/<name>.md
   ```

   Fix it until it passes. It checks that the five required sections have content, that the decision table and the checkbox acceptance criteria exist, that the status is one of `draft`, `confirmed`, `partially-implemented`, `implemented`, `withdrawn`, and that no `TODO:` placeholder is left. On commit, the pre-commit hook removes the template's HTML comments and regenerates the dashboard.
6. **Hand it over**: commit with `conventional-commits` (`docs(prd): ...`); to open a pull request, use `generate-pr-message`.

## The list you always end with

Before finishing, list the **risks and open items**: dependencies and assumptions you could not verify yourself or are still unsure about, each with who to ask or how to confirm it. If there really are none, say "This PRD has no known open risks."

## Afterwards

- Once the requester confirms, set `status: "confirmed"`, then run `prd-to-spec`.
- After a PRD is confirmed its requirements are not edited again; only the status and the completion note added at wrap-up change. If the requirements change, open a new PRD, set the old one to `withdrawn`, and say at its top which PRD replaced it. The file name is the primary key and cannot be renamed or deleted.
