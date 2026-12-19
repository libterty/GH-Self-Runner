---
name: writing-agent-instructions
description: >-
  Write or change instructions that coding agents read: CLAUDE.md and AGENTS.md
  (source .rulesync/rules/overview.md), the rules in .rulesync/rules/, the
  skills in .rulesync/skills/, and whether a piece of feedback should become a
  rule and at which layer. Use when the user says "put this in CLAUDE.md",
  "write a skill", "this skill needs changing" or "the rules are too long". For
  docs that people read, see runbook, align-spec and report.
---
# Writing instructions for agents

## Which layer

| Where | When it is read | What goes there |
|---|---|---|
| `CLAUDE.md` and `AGENTS.md` (source `.rulesync/rules/overview.md`) | Loaded in every conversation | What every task needs: which docs are authoritative, the outline of the development flow, traps that fail silently, the doc map |
| `.rulesync/rules/<topic>.md` | Loaded in every conversation (separate files) | Topic rules that span tasks, such as the working agreements |
| `.rulesync/skills/<name>/` | When called up by its description | The full method for one kind of task: flow, rules, checklist |
| `docs/` | When pointed to | Current state, steps and decisions for people; instructions link to them instead of copying |
| Personal memory (`~/.claude/`) | Loaded automatically | Personal preferences and cross-project facts; never in the repository |

The two always-loaded layers take context in every conversation, so they hold only what an agent would get wrong without knowing; details move into skills. Write each thing in one place and point to it from elsewhere; with two copies, one is always missed when it changes.

## How to write a rule

- **Write only the practice.** Each rule says directly what to do: "Stage explicit paths; do not use `git add -A`." Do not quote the user, give dates, or tell the story of a rejected PR or an incident. When a reason is needed, give one technical sentence.
- **For things that fail silently, write the symptom.** Start with "Note:" and say in the sentence what doing it wrong looks like: "CI shows as passed, but those jobs were actually skipped." Use "Key:" for the most critical ones that cause damage when broken.
- **Write traps as symptom, cause, fix.** Readers search from the symptom.
- **Write real values.** File names, commands and settings keys are the real ones, not `<your-config>`; when a value truly depends on the environment, give the command that finds it. Make sure every referenced file exists.
- **Say where a rule does not apply.** When a rule holds only in one directory, environment or kind of task, say so, or it gets applied where it should not.
- **Refer to sections by heading or anchor**, not by section number; when the numbers change, every reference breaks.
- **Use the terms in `docs/concepts/glossary.md`**, and avoid the words in its _Avoid_ lists.
- Write in English, without emoji. The only Chinese allowed under `.rulesync/` is the examples in the `zh-tw-translation` skill.

## Whether feedback becomes a rule

| The feedback | Where it goes |
|---|---|
| Concerns only this task | Nowhere, or into a handoff (`handoff`) |
| A personal preference of the user that holds across projects | Personal memory |
| Everyone on this project must follow it, and it can come up at any time | `.rulesync/rules/` or CLAUDE.md |
| Comes up only in one kind of task | That kind of task's skill |
| Code or CI in the repository already blocks it | Nowhere; if code can block it, do not rely on text |

Whatever code or CI can block is better written as a check; text rules only fill the gaps.

## How to write a skill

**The description decides whether it gets called up.** It says three things:

1. What the skill does (one sentence)
2. When to use it: what the user would say ("write the changelog", "this report is hard to read"), and the files or directories involved
3. When not to use it, and which skill to use instead

**Order of the body**: one or two sentences of purpose, the flow (numbered steps, each actionable), the rules, then a checklist for after writing. Every checklist item can be answered yes or no.

**Length**: when a skill grows past about three hundred lines, move reference material into files in the same directory (for example `reference/` or `template.md`), and keep only the flow and rules in the body, to be read when needed.

**Frontmatter** has only `name` and `description`. `name` matches the directory name, in kebab-case.

## After changing

1. Change only the sources under `.rulesync/`, run `make rulesync`, and commit the generated `CLAUDE.md`, `AGENTS.md`, `.agents/`, `.claude/` and `.cursor/` with them. Editing the output directly is overwritten, and `make rulesync-check` blocks it.
2. Search the other skills and rules for statements that contradict this change: `grep -rn "<keyword>" .rulesync/`. When you change a practice, reread every place that refers to it sentence by sentence; do not rely on grep alone.
3. When a statement no longer holds, rewrite it; do not keep the old text and add a correction.
4. Use a new skill once on a real task to see whether its description calls it up at the right time and whether the flow gets stuck anywhere.
