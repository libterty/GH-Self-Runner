---
name: align-spec
description: >-
  Two jobs: after a feature is built, compare docs/spec/ with the
  implementation, remove the planned tags of what is done in both languages, and
  mark the PRD implemented and archive it; and the writing rules for docs/spec/.
  Use when the user says "align the spec", "wrap up", "make the spec read like a
  person wrote it", "I can't follow this spec", or when you rewrite an existing
  spec or fix the spec while fixing a bug. Writing a new spec from a confirmed
  PRD is prd-to-spec (it still follows the writing rules here). Not for
  operating procedures (docs/operations/, docs/getting-started/) or decision
  records (docs/adr/).
---
# Aligning and writing specs

A spec describes how the system works now and is the long-lived source of truth. The reader is **an engineer with no prior context who has to decide from this page alone what the system does today**, not a machine and not the author who already knows the answer.

This skill covers two things that usually happen together: wrapping up after a feature is built, and rewriting the passages you touch so they follow the writing rules. The skeleton is `docs/spec/_template.md`; the directory rules are in `docs/spec/README.md`.

Every spec is an English page plus a `.zh-TW.md` translation. **The English page is canonical; change the translation in the same change**, following the `zh-tw-translation` skill. `make docs-check` fails when only one side changed or when the two sides carry different planned tags.

## Wrapping up

1. **Find the scope**: the PRD this work implements and the specs it affects.
2. **List the tags**:

   ```bash
   grep -rn "planned: <PRD file name without .md>" docs/spec/
   ```

3. **Check each passage** against the actual code, the tests and the results of verifying after deployment.

   | Result | What to do |
   |---|---|
   | Built, and it behaves as the spec says | Remove the tag and rewrite the passage from target behavior into current behavior |
   | Built, but it behaves differently | **The implementation wins: fix the spec** to describe what is there. Do not leave two contradicting statements side by side |
   | Not built yet | Keep the tag |

   When the feature sits behind a switch (see [What goes behind a feature switch and what takes effect on deploy](../development-workflow/SKILL.md#what-goes-behind-a-feature-switch-and-what-takes-effect-on-deploy)), "built" means the code is merged and the acceptance criteria were verified in an environment where the switch is on. When you remove the tag, write the switch into the spec: its name, default and what turning it on does.
4. **Do the same in the `.zh-TW.md` page.** Remove the same tags and translate the rewritten passages, so both pages keep the same headings and the same tag set.
5. **Update the PRD status**:
   - Everything done: set `status: "implemented"` and archive it in the same change, as below.
   - Partly done: set `status: "partially-implemented"` and add a note at the end of the PRD saying what is done and what is not. The file stays at the top level and the remaining tags stay.
6. **Check and regenerate the dashboards**:

   ```bash
   bash scripts/docs-governance-spec.sh
   bash scripts/docs-governance-prd.sh dashboard
   python3 scripts/docs_i18n.py check
   ```

   Without an argument, the spec script removes the tags of PRDs already marked `implemented` from both languages, lists the files it changed and regenerates the dashboards. `check` does the same checks without writing anything, as CI does.
7. **Run a subagent review**: does the spec cover the PRD's acceptance criteria, does it follow the writing rules, do relative links resolve, and was any other doc missed (both languages)?
8. **Commit** with `conventional-commits` (`docs(spec): ...`).

### Archiving

A PRD marked `implemented` is archived in the same change. The top level of `docs/prd/` holds only requirements in progress, so its file list is the to-do list.

1. Move the file and **keep the file name exactly the same**. A PRD's file name cannot be renamed or deleted; the pre-commit hook and the CI `docs-check` allow only "the same name moved into `__ARCHIVED__/`":

   ```bash
   git mv docs/prd/<name>.md docs/prd/__ARCHIVED__/<name>.md
   ```

   Move any attachments with it.
2. Fix the links: `grep -rn "<name>" . --exclude-dir=.git` finds every reference; change them using the table in `docs/prd/README.md#what-to-do-when-you-move-a-prd-into-__archived__`. In the moved file itself, `../` links into `spec/` and `adr/` become `../../`.

## Writing rules

### Structure

- Start with one paragraph on what the page covers and where the system boundary is, then what it does **not** cover and where that lives. No summary paragraph.
- The `##` sections are not fixed. A typical spec has Overview, Key terms, How it works, Configuration, Contracts, Limitations and Verification status; keep the ones the page needs, in that order.
- **`###` headings carry no numbers** and are named after the thing the reader is looking for: "Both tables are written in one transaction", "Where the field's value comes from", "How many retries and how far apart". Not component names, and not format names such as "Core requirements".
- **Never put a planned tag or anything else that changes later in a heading.** The anchor is computed from the heading, and every `path#anchor` reference in code, tests and other docs breaks when it changes. A whole section that is not built carries its tag on the first line of the section body.
- Renaming a heading changes its anchor. Update every reference in the same change; `make docs-check` and `tests/test_doc_references.py` report the ones that break.
- Facts with three or more columns and the same structure per row go in a table, not a long list.
- One paragraph covers one thing. More than five lines usually means two things stuck together.

### Wording

- No emoji or icons. Say how dangerous something is in words; see [Content requirements](#content-requirements). The only exception is the planned tag `` `[planned: ...]` ``, a machine marker read by the governance script.
- Emphasis is bold only, at most once per paragraph. Normative keywords (`**MUST**`) and the constraint name at the start of a list item do not count as emphasis.
- **At most one MUST or MUST NOT per sentence.** Say what a plain sentence can say in a plain sentence, and keep the keyword for the one rule someone will really get backwards:
  - Before: The frontend **MUST** ignore undefined fields and **MUST NOT** stop or fail to render because of them.
  - After: The frontend ignores undefined fields and **MUST NOT** stop or fail to render because of them.
- No inflation: not "critical", not "dramatically improves".
- No filler or AI tone: "It is worth noting that", "In summary", "First, second, finally", "leverage", "robust", "seamless".

### Written for the reader

- Write **what the system actually does**, not what the author was thinking. Reasons for decisions go into `docs/adr/`.
- Every constraint must say **what happens if it is violated**. A constraint without a consequence is usually a guess.
- Answer the reader's most likely next question in place, or link to it.

## Content requirements

**Define terms before using them.** Terms used across the project are defined in `docs/concepts/glossary.md`; link there. A spec's own Key terms table holds only the terms specific to that page. Use one name per thing across the whole page, the same one the glossary uses.

**Always write actual values.** List every allowed value; do not write "etc.". When a value really differs by environment, give the command or the setting file that shows it.

**Make dangerous things read as dangerous.** The ones that most need marking are the failures that report nothing: the tests stay green and the service looks healthy, but something is broken. Write them as a complete sentence that starts in bold and says what goes wrong:

> **When you change a field definition on this page, change the contract test's assertion table too: it asserts each field, and if the two drift apart the test keeps checking the old definition and nothing reports an error.**

"Remember to keep this in sync" carries no weight at all.

**Keep current and target behavior apart.** When one passage has both "it works like this now" and "it will work like this", write the current behavior first, then "Target behavior:" followed by the target, with the planned tag.

**Name the boundaries.** Say where the things this page does not cover live: operating steps in `docs/operations/`, reasons for decisions in `docs/adr/`, acceptance criteria in `docs/prd/`, variables and defaults in `docs/configuration/`.

**Say when you are not sure.** What was not run for real is "Not verified"; what was inferred only from reading the code is "Static review only"; what is still open is "To be confirmed", with how to confirm it.

## Checklist

- [ ] An opening paragraph that says what the page covers and what it does not
- [ ] `###` headings have no numbers and name what the reader is looking for
- [ ] No planned tag or other changing text in any heading
- [ ] Every term can be looked up, and each thing has one name across the page
- [ ] Facts with the same structure are in a table
- [ ] No emoji or icons (planned tags excepted)
- [ ] At most one MUST or MUST NOT per sentence
- [ ] Every constraint says what happens when it is violated
- [ ] Every silent failure has a bold, complete sentence that says what goes wrong
- [ ] No inflation, filler or AI tone
- [ ] No leftover decision reasons or history
- [ ] What was not run for real is marked "Not verified", "Static review only" or "To be confirmed"
- [ ] Relative links point to files and anchors that exist
- [ ] Planned tags remain only on what is really not built
- [ ] The `.zh-TW.md` page changed in the same change, with the same headings and the same tags

## Rewriting an existing passage

You do not have to rewrite a whole page at once. **Rewrite the passages this change touches** and leave the rest. When you rewrite:

- **Do not weaken a warning.** When you remove an icon, say the same weight in words; do not delete the sentence.
- **Do not change facts.** This is a rewrite of wording and structure, not a new review. If a statement is no longer true, raise it separately.
- **Keep the uncertainty labels** ("Not verified", "Static review only", "To be confirmed") as they are.
- **Do not touch planned tags**, except to move one out of a heading onto the first line of the section body.

## Upkeep

- When a change touches behavior a spec describes, change the spec in the same pull request.
- When a statement is no longer true, rewrite it. Do not keep the old text and add a correction above it: after a few rounds the same topic has several contradicting statements, and whoever follows them literally does the wrong thing.
- Decision context goes into an ADR; the spec describes only the current state.
