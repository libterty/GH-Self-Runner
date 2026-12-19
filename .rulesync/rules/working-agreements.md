---
root: false
targets: ["*"]
description: "Collaboration conventions: how to communicate, habits for running commands, which actions need approval each time, and how to report status"
globs: ["**/*"]
---
# Working agreements

## Communication

- Reply in the user's language, including progress updates between tool calls. Drift is most likely right after reading logs or docs in another language.
- When asked "how does this work" or "in plain words", give a three-to-five-sentence answer first, without sections and without covering every branch; add detail when asked. Verification results and deliverable docs are exempt.
- When the user has to choose between two or more options, give them options to pick from: use the question tool if there is one (in Claude Code, AskUserQuestion), otherwise a numbered list. Put the recommended option first and mark it; ask at most four questions at a time. A plain yes-or-no question is one sentence.
- No emoji in pull request descriptions, PRDs, specs or docs. When editing an existing passage, clean up only the lines you wrote; when removing symbols, do not collapse whitespace globally, which breaks the indentation of code blocks and the nesting of lists.
- When replying to people outside the project (customers, other teams), give the rule that will hold from now on. A temporary behavior the code happens to have today is not an answer; if the rule is not decided yet, settle it with the owner first, then reply.
- When editing a document the user wrote, change only the passages they named, edit the latest version on disk (they may have changed it in the meantime), and keep the document's style.

### Posting pull request comments for the user

- Draft them in the conversation first: conversational, short, one point per comment, no preamble. If the user edits a draft, post the edited version, and only the comments they named.
- An inline comment can only attach to a line inside a diff hunk; outside that, use a file-level comment (`subject_type: "file"`). Reply to an existing thread with `pulls/<N>/comments/<id>/replies`.
- After posting, check where each comment landed with `gh api repos/<owner>/<repo>/pulls/<N>/comments`. After the author pushes a new commit, `line` becomes null; look at `original_line`.

## Running commands

- Run commands that may take more than a minute in the background; you are notified when they finish. Do not block in the foreground or wait in a sleep loop.
- Do not end a background command with `| tail` or `| grep`: they buffer, so the output file stays empty while the job runs and it looks stuck. Filter when you read the output file.
- When watching a long job, judge success by the progress lines it prints and its exit code, not by grepping for `Traceback` or `ERROR`: a harmless warning can carry a stack trace, and the watch stops at the first one.
- **Do not pipe a check that decides the next step (lint, tests) and then chain `&&`**: in `ruff check | tail && git commit`, `&&` sees the exit code of `tail`, so a failure still commits.
- A tool call that was interrupted or rejected may have partly run. Before reporting "nothing ran", check for side effects: file contents, remote objects, databases. For a rejected edit, check the file's current state before deciding whether to redo it.
- Before running a test suite or script that writes files (generators, formatters, checks that regenerate docs), make sure the working tree is clean, or run it in an isolated worktree; otherwise its changes mix with yours and cannot be told apart.

### Working tree and worktrees

- By default, work in the main working tree, where the user sees the diff in the IDE. Open a worktree only when the main working tree is busy with a long-running process, and tell the user which folder holds the diff.
- `git worktree add` without a start point uses that repository's current HEAD, which may not be the branch you think. Always give a commit SHA or `origin/<branch>` as the start point.
- A shell in a worktree may still carry the main working tree's `VIRTUAL_ENV`: `uv pip install` then installs into the main venv, or even points the main venv's editable install at the worktree. In a worktree, install packages with `uv pip install --python .venv/bin/python ...` and run tests with `env -u VIRTUAL_ENV`.

## Actions that need approval each time

Each of these needs the user's explicit approval every time; an earlier approval does not carry over:

- merging a pull request, deploying, releasing, tagging
- writing data to a shared or external environment (databases, cloud resources, third-party services)
- sending anything outward: pull request comments, issues, chat messages, email
- force pushing, deleting branches or files, rewriting history

Deploy only **merged** code to a shared test environment. While a pull request is open, do not push the feature branch there to "verify after deploying"; verification on a branch stays local. The merge decides when to deploy, not the verification plan. Exceptions need the user to say so explicitly.

Before writing to a shared environment, look up its current state read-only and keep a snapshot. Prefer adding or updating over deleting or overwriting in bulk. Undo test writes when done and compare against the snapshot item by item.

When the user is away, finish the plan that was agreed; do not stop to ask "should I continue". When you reach one of the actions above, stop at that point and list clearly what needs deciding.

Before acting on someone else's pull request or branch, if it is not the one just discussed, was opened by someone else, or needs changes before it can merge (conflicts, red CI), confirm in one sentence: "Is it #NNN (whose, title)?". One digit off touches someone else's branch, and that is hard to undo.

## Features and large changes

Follow the `development-workflow` skill: understand the architecture first, implement, run a subagent review, fix, rerun the verification, then open the pull request.

## Reporting status

- When reporting CI results, look at **the latest push** (`gh pr checks`); do not reuse an earlier impression. A job skipped by a path filter is not a pass.
- If tests fail, say so and attach the output; if you skipped a step, say you skipped it. When something is done and verified, say it is done, without extra hedging.
