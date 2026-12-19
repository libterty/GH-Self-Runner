---
name: handoff
description: >-
  When the context is nearly full and about to be compacted, write the state of
  the current task into a handoff file under tmp/handoff/ for your
  post-compaction self to read. Use when the user says "write a handoff",
  "/handoff", "save before it fills up" or "record this before compacting", or
  when you see the context is nearly full and the task is not finished.
  Long-lived facts that outlast this task go into memory; operating steps go
  into docs/operations/; how the system works goes into docs/spec/.
---
# Handoff before compaction

## Who it is for

**Yourself after compaction**: you remember this repository but nothing about what happened in the last few hours.

Compaction replaces the conversation with a summary you do not control. The summary usually keeps what was done, but loses the three things below, and they are exactly what is most expensive to redo:

| What the summary almost always loses | What happens without it |
|---|---|
| Paths that were tried and failed | You try a method already proven not to work |
| Rejections and preferences the user stated | You offer a solution the user already rejected |
| State not yet cleaned up | You forget uncommitted changes, a background process still running, or which environment you are connected to |

The results are in git log; these three are not. The handoff exists to keep these three.

## When to write one

- The user runs `/handoff`, or says the context is nearly full or to save before compacting
- You see the context-nearly-full notice and the task is not finished

Do not write one when the task is done, committed and has nothing left open.

## Where it goes and what it is called

```
tmp/handoff/YYYY-MM-DD-HHmm-<task slug>.md
```

- `tmp/` is in `.gitignore`; **handoffs are never committed**: they hold unsettled assumptions, failed attempts and internal discussion.
- Take the time from `date +%Y-%m-%d-%H%M`. File names sort lexically, so the newest is `ls tmp/handoff/ | tail -1`.
- `<task slug>` is the current branch name without its prefix, for example `feat/ABC-123-export-csv` becomes `export-csv`.

## Every handoff stands on its own

After compaction you read only the newest one. Before writing, read the previous one and carry over what **still holds**; delete what is stale or reduce it to one line:

- A pitfall that is solved: delete it
- A PR that is merged: one line with the commit SHA
- An assumption that was confirmed or disproved: move it to the matching section with the conclusion

Repetition between old and new files is fine; standing on its own matters more than being short.

## Structure

In the order your post-compaction self reads it, so the first line is enough to pick up:

1. **Current state in one sentence**: what you are doing and the concrete next action
2. **Paths not to try again**: what was tried, how it failed and why
3. **Instructions and rejections the user stated explicitly**: including "do not touch X" and "do not commit yet"
4. **Task status**: done, in progress (which step), not started
5. **PRs and commits already in**: number, the real SHA, one sentence each
6. **Pitfalls hit**: symptom, cause, workaround
7. **Data and findings**: the conclusion and **where the number came from** (which run, sample size, conditions)
8. **Files to read first**: path, why, which part
9. **Environment and state not cleaned up**: uncommitted changes, background processes, the environment and account you are connected to, open tunnels or connections
10. **Unsettled assumptions and items to verify**

A section with nothing in it says "None"; do not delete it. An empty section is information too ("Paths not to try again: None" means this round went smoothly).

## Hard requirements

**Every value is one you actually fetched.** PRs from `gh pr list --state merged --limit 10`, commits from `git log --oneline`, the branch from `git branch --show-current`, the time from `date`. A number written from memory costs more than no number: your post-compaction self cannot tell it is wrong and will use it.

```
Good: #278 (a1b2c3d) adds the retry settings to every example config
Bad: the config PR merged last week
```

**A finding without a source is marked "Not verified".**

```
Good: path F passes about 0.72 of the time (local, n=96, one run, noise not estimated); not verified to be stable
Bad: path F does worse
```

**"Paths not to try again" must be specific enough to stop a retry.** Writing only "tried A, did not work" makes your post-compaction self think "maybe it was done wrong" and try again. Write how it failed:

```
Good: tried a keyword filter before routing and dropped it. The wording of these sentences varies too much; the filter
      blocked 12 cases that used to pass, a net loss. Before trying this direction again, solve "how to recognize these
      sentences without looking at meaning".
Bad: tried a keyword filter, it did not work well.
```

**Leave out**: anything findable in the repository (architecture, the rules in CLAUDE.md), large blocks of code (give the path and line numbers), pleasantries and progress percentages.

## The line between handoff and memory

| | Where it goes |
|---|---|
| Facts that outlive this task (user preferences, standing project constraints, locations of external resources) | memory |
| State that concerns only this branch and this task | `tmp/handoff/` |

The test: **would you need it next month on an unrelated branch?** If yes, it goes into memory, and the handoff points to it in one line; do not write it in both places.

## After writing

Leave these two lines in the conversation so the user can copy them right after compaction:

```
Handoff: tmp/handoff/<actual file name>.md
After compacting, send me: read the newest handoff in tmp/handoff/ and continue.
```

## Before handing it over

Read it as someone who has only this file:

- [ ] After the first line, you know the next action
- [ ] "Paths not to try again" is specific enough to stop a retry
- [ ] Every PR number, SHA and figure was actually fetched this time
- [ ] Everything still valid from the previous handoff was carried over
- [ ] No long-lived fact that belongs in memory
- [ ] The file is under `tmp/` and will not be committed
