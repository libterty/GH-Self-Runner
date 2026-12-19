---
name: runbook
description: >-
  Write or rewrite procedural docs: step-by-step pages in docs/getting-started/
  (first setup), docs/operations/ (how to check, fix, deploy, what to do when
  something breaks) and docs/contributing/ (development and release
  conventions), explanations in docs/concepts/, and command-only cheat sheets.
  Use when the user says "write this up as a runbook", "show me how to do it",
  "document this procedure", "troubleshooting guide", "make a cheat sheet", or
  when you are turning operating knowledge that exists only in a conversation
  into a doc. Investigation and measurement results go to report; how the system
  works to align-spec; decision records to adr-madr.
---
# Writing runbooks

A runbook lets someone with no prior context follow it to get something done or find out what is wrong. It does not explain the architecture or record decisions. The skeleton is `template.md` in this directory.

Every page is English, plus a `.zh-TW.md` translation written in the same change with the `zh-tw-translation` skill. The rules for pairs are in `docs/contributing/documentation.md`.

## What becomes a runbook

- Things with clear steps that are done more than once: reading logs, deploying, releasing, rotating a credential, tracking down one kind of fault
- Operating knowledge that today lives only in one person's head or one conversation
- Anything someone will follow under pressure when something breaks

## Where it goes

| What the page is | Path |
| --- | --- |
| First setup: requirements, quick start, onboarding a repository | `docs/getting-started/<topic>.md` |
| Steps to deploy, operate or fix the running system | `docs/operations/<topic>.md` |
| Development, release and collaboration conventions | `docs/contributing/<topic>.md` |
| An explanation that builds understanding of how a part works | `docs/concepts/<topic>.md` |
| A cheat sheet you or a colleague paste from while operating | Next to the runbook it serves, or where the user says |

When you add a page, add a row to the index of its directory (for example `docs/operations/README.md` and its `.zh-TW.md`, or `docs/README.md`), and a row to the doc map in `.rulesync/rules/overview.md` (heading "Doc map"), then run `make rulesync`. Do not edit `CLAUDE.md` directly; it is generated.

## Cheat sheets are commands only

A cheat sheet is pasted from while operating; the reasons, pitfalls and verification notes are already in the runbook. So it is written differently:

- Commands only, in bash code blocks, each block with a one-line `#` comment. For details, add one line "Details: <runbook path#anchor>".
- When readers paste a whole block into an interactive shell: zsh does not accept `#` comments by default, so a trailing comment becomes an argument. Put `setopt interactive_comments` on the first line of the block, or write no trailing comments.
- Copy values meant for the clipboard (passwords, tokens) with `jq -j`, not `jq -r`: `-r` adds a newline, and the pasted value is wrong.
- When changing a user's existing cheat sheet, touch only the parts they named, and keep its style and length.

## Writing rules

### Structure

- Start with one paragraph: who the page is for, what it covers, and where the related pages are. No summary paragraph.
- Name `##` sections after the reader's action: "Deploy or redeploy", "Check health", "Rotate the PATs", "Roll back". Not after system components.
- **A procedure the reader follows in order uses `Step N — <action>` headings** (`## Step 1 — Prepare the inventory`, or `###` inside a larger section). Other headings carry no numbers. Refer to a section as `path#anchor`.
- Never put anything that changes later (a date, a version, a planned tag) in a heading: the anchor changes with it.
- Facts that can be listed go in a table; steps go in a numbered list, one action per step.
- A Mermaid diagram follows [Mermaid diagrams](../align-spec/SKILL.md#mermaid-diagrams) in `align-spec`.

### Wording

- No emoji or icons. Emphasis is bold only, at most once per paragraph; for warnings, start the sentence with "Note:" or "Key:".
- No inflation, no filler ("It is worth noting that", "First, ... Next, ..."). Say what to do; do not first explain why the section exists.

### Written for the reader

- Write the reader's actions and what they will see, not what happens inside the system.
- Every step must be checkable: what the screen or output looks like when it worked.
- Where the reader may be unsure halfway through, say to stop, who to contact, and what information to bring.

## Content requirements

**Use values you actually looked up.** Write the real resource names, log paths and command output, not `<your-log-group>`. When a value really differs by environment, give the command that finds it and add a "What changes in another environment" table.

**Commands must run as copied.** Use the CLI where there is one. For UI steps write the full path `A → B → C`, not "find it in the console".

**A known pitfall has three parts**: the symptom, the real cause, and how to confirm and fix it. Readers search from the symptom. When the error message points somewhere else, say so, for example "the message is `400 Bad Request` and does not mention permissions".

**Say which environment it applies to.** Many problems exist in only one environment; name it.

**Say when you are not sure**: what was not run for real is "Not verified", what was inferred from reading code is "Static review only", what is still open is "To be confirmed", with how to confirm it.

## Checklist

- [ ] Every identifier is a real value, or comes with the command that finds it
- [ ] Commands run as copied, with no leftover placeholders
- [ ] Every known pitfall has a symptom, a cause and a fix
- [ ] It says which steps apply to only one environment; values that differ by environment have a table
- [ ] Every step says what you see when it worked
- [ ] What was not run for real is marked "Not verified"
- [ ] No emoji, inflation or filler
- [ ] Section names are the reader's actions; sequential procedures use `Step N —`
- [ ] Added to the directory index and the doc map in `.rulesync/rules/overview.md`; relative links resolve
- [ ] The `.zh-TW.md` translation changed in the same change, with the same headings

## Rewriting an existing page

- **Do not weaken a warning.** When you remove an icon, say the same weight in words; a common way is to move it into a "Notes" table or rewrite it as a sentence that starts in bold.
- **Do not change facts.** If a statement is no longer true, raise it separately; do not adjust values or conclusions on the side.
- **Keep the uncertainty labels.**

## Upkeep

A runbook is tied to concrete resource names, commands and screens, so it goes stale faster than architecture docs. When a change touches a procedure a runbook describes, change the runbook in the same pull request. When a statement is no longer true, rewrite it; do not add corrections on top.
