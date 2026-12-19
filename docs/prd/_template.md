---
status: "draft"
---

# PRD: TODO: title

<!-- File name: YYYY-MM-DD-<kebab-case>.md, where the date is the day you create it. The file name is the primary key and cannot be renamed after creation. Allowed status values: draft, confirmed, partially-implemented, implemented, withdrawn. PRDs are English-only. Replace every "TODO: " with real content and delete the comments before you commit. -->

## 1. Background and goals
<!-- State the pain, why now, and what success looks like. Use bullets, not long prose. -->
- Pain: TODO: what is stuck today
- Goal: TODO: what success looks like, measurable

## 2. Non-goals
<!-- List the neighboring features that people are most likely to assume are included but are not part of this change. -->
- Not doing: TODO: the adjacent feature that is out of scope

## 3. Requirements
<!-- Write the core logic as the decision table below, not as a story. Give error paths and concurrency conflicts a row each. -->

| Given | When | Then | Fallback |
| :--- | :--- | :--- | :--- |
| TODO: precondition | TODO: user or system event | TODO: expected state change or output | TODO: what happens on failure |

## 4. Scope of change
<!-- Give exact paths. prd-to-spec uses this section to decide which specs to change. -->
- Spec: TODO: `docs/spec/<area>.md`
- Code: TODO: `roles/<role>/`, `ci-scheduler/<package>/`

## 5. Acceptance criteria
<!-- Every item must be writable as a test assertion. No adjectives. -->
- [ ] TODO: when <action> happens, <measurable result>

## 6. Open questions
<!-- Points that are not decided yet. Once decided, move them into the section above and delete them here. -->
- None
