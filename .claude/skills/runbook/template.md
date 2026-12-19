<!--
  This skeleton has the shape of "change one setting or switch". For a troubleshooting page or a
  one-off task, delete the sections you do not need and use "Find your symptom" (Symptom | Section)
  followed by one section per symptom: symptom, cause, how to confirm, how to fix.
  The first line of the page is the language switch line described in
  docs/contributing/documentation.md (heading "Keep both languages in step").
  Write the .zh-TW.md translation in the same change with the zh-tw-translation skill.
  Delete every HTML comment and angle-bracket placeholder before you commit.
-->

# <Task>

For <who reads it and what background they need>. This page covers <which operation> and <how to undo it>. <Where the related pages are: how it works in ../spec/<page>.md, faults in ../operations/troubleshooting.md.>

| Item | Value |
| --- | --- |
| Affects | <who or what is affected> |
| Takes effect | <where the change applies> |
| Reversible | <yes, with the Roll back section; or no> |
| Other systems affected | <none, or which> |

## Before you start

| Environment | Where | Resource name |
| --- | --- | --- |
| `<env>` | <host or account> | <real name> |

<One line on what is easiest to pick wrong.>

## Step 1 — <Action>

1. <One action per step. Labels in the UI in bold.>

   ```bash
   <command that runs as copied>
   ```

   It prints <what the output looks like when it worked>.

<What to do when you are unsure halfway through.>

## Step 2 — <Action>

1. <Action>

## Verify

**First: <a check with no delay>.**

<How to look.>

**Second: <a real operation>.**

<How to look, and how many repetitions count.>

<!-- What users see and how long it takes to apply: write measured values and the environment they were measured on. Without a measurement, give the range from the official docs and mark it "Not verified". -->

## Roll back

1. <Action>

Confirm it is rolled back: <what you see>.

## What changes in another environment

| Value | `<env A>` | `<env B>` |
| --- | --- | --- |
| | | |

## Notes

| Item | Detail |
| --- | --- |
| Do not | |

## When to stop

Stop and contact <who> when:

- <symptom>

Bring <which output or information>.
