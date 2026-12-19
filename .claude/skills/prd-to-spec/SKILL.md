---
name: prd-to-spec
description: >-
  Write a confirmed PRD into docs/spec/ (English page and its .zh-TW.md
  translation), with planned tags on behavior that is not live yet, so the
  requester can review the spec before implementation. Use when the user says
  "the PRD is confirmed", "write the PRD into the spec", "write the spec before
  building it", or when a PRD's status becomes confirmed and no code has been
  written yet. While the PRD is still a draft, go back to create-prd; to wrap up
  after the feature is built, or only to rewrite existing spec text, use
  align-spec.
---
# Writing a PRD into the spec

Goal: before implementation starts, write into the spec what the system will look like once the PRD is done, so the requester can check it. `docs/spec/` holds both the behavior that is live and the behavior that is decided but not built yet; planned tags tell them apart.

Precondition: the PRD's status is `confirmed`.

## Steps

1. **Find the affected specs**: read the PRD's "Scope of change" section and the current `docs/spec/`. When no page covers the feature area, copy `docs/spec/_template.md` to a new page, one per feature area, and add its `.zh-TW.md` translation.
2. **Turn the requirements into system behavior and contracts.** Follow [Writing rules](../align-spec/SKILL.md#writing-rules) and [Content requirements](../align-spec/SKILL.md#content-requirements) in `align-spec` from the first draft; do not wait for the wrap-up to fix them. In short:
   - Sections follow the template (Overview, How it works, Configuration, Contracts, Limitations, Verification status; keep the ones the page needs). `###` headings carry no numbers and are named after what the reader is looking for.
   - At most one MUST or MUST NOT per sentence, kept for the rule someone will really get backwards, with what happens when it is violated.
   - No emoji or icons. In prose, say "not built yet".
   - Use GIVEN / WHEN / THEN when behavior branches or depends on prior state; a simple rule is a plain sentence.
   - Define interfaces and data exactly in code blocks (YAML, JSON, Go types).
   - Draw cross-system flows and state transitions as a Mermaid diagram, following [Mermaid diagrams](../align-spec/SKILL.md#mermaid-diagrams) (quoting, no lowercase `end`, no planned tag inside the diagram).
3. **Add planned tags.** Copy the format exactly; the governance script matches it:

   ```markdown
   `[planned: YYYY-MM-DD-slug]`
   ```

   `slug` is the PRD file name without `.md`.

   | Where | What it covers |
   |---|---|
   | First line of the section body | The whole section |
   | End of a list item or sentence | Only that item and the indented items under it |

   **Never put a tag in a heading**: removing it later changes the heading's anchor and breaks every `path#anchor` reference. When one passage belongs to several PRDs, list several tags side by side; do not merge or rewrite existing tags.
4. **Translate into the `.zh-TW.md` page in the same change**, following the `zh-tw-translation` skill. The translation carries exactly the same English tags in the same places, and the same headings.
5. **Change only the passages this PRD affects.** Leave the rest of the spec alone.
6. **Check**:

   ```bash
   bash scripts/docs-governance-spec.sh
   python3 scripts/docs_i18n.py check
   python3 scripts/docs_i18n.py links
   ```

   A tag that names a missing or withdrawn PRD, a malformed tag, a tag in a heading, or different tag sets in the two languages are rejected. Once it passes, the dashboards are updated.
7. **Run a subagent review**: does the spec cover every row of the PRD's decision table and every acceptance criterion, does it follow the writing rules, and was any other doc missed (`docs/concepts/glossary.md`, other specs, `docs/configuration/`, `docs/operations/`, in both languages)?
8. **Show the requester a preview**: which pages changed and what behavior each one adds or changes. Once confirmed, commit with `conventional-commits` (`docs(spec): ...`).

After the feature is built, wrap up with `align-spec`.
