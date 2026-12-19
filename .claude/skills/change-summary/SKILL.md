---
name: change-summary
description: >-
  Write "one sentence per change" lists: release notes for a tag, a changelog, a
  release announcement, or a summary of several PRs. Use when the user says
  "what changed in this release", "one line per PR", "write the changelog" or
  "put together the release notes". The title and description of a single PR use
  generate-pr-message; commit messages use conventional-commits.
---
# Change summaries

The reader is someone deciding whether to deploy this and what extra work the deployment needs, not someone trying to understand how a bug happened. Causes, symptoms, how often it reproduced and measured numbers stay in each PR's description and commits; the summary answers only **what changed**.

## Sentence pattern

One sentence, starting with a verb, no trailing period. Use plain verbs such as "Fix", "Add", "Change", "Remove", "Unify" or "Relax":

```
Fix <the behavior that was wrong>
Add <the thing>
Change <the setting or parameter> to <the new approach>
```

At most about 12 words. If it does not fit, the change is not understood well enough yet; it does not need a second line.

## Write the problem, not a before and after

Write what was wrong, not "it used to do A, now it does B". The contrast doubles the length of the line, and the reader only needs the first half.

| Do not | Do |
| --- | --- |
| Failed uploads are no longer skipped silently; the user is told which file did not upload | Fix missing notice when an upload fails |
| Search results are now sorted by update time instead of creation time | Fix search result order to use update time |
| Exports no longer miss the data on the last page | Fix exports missing the last page |
| Retry interval changed from a fixed 1 second to exponential backoff to avoid overloading downstream | Change the retry interval to exponential backoff |

## Patterns to avoid

- Contrast: "no longer X, instead Y", "now Y, previously X", "used to X, now Y"
- A purpose tail: "so that...", "to avoid...", "to make sure...". A summary does not explain why
- Personification: "quietly", "complains", "pops up". Describe system behavior in system terms
- The cause packed into the summary: "because the sort column was cut off by LIMIT, ..."
- Several sentences in one cell. If there really are two things, join them with "and": "Fix search for names with spaces and raise the query limit"
- Emoji and icons

## Label the kind of every change

The summary table has a Kind column, and each item is labeled Fix, Feature or Data opening; the kinds and their release conditions are in [What goes behind a feature switch and what takes effect on deploy](../development-workflow/SKILL.md#what-goes-behind-a-feature-switch-and-what-takes-effect-on-deploy). A Feature row also names its switch and default. Readers use this column to tell what takes effect on deploy and what waits for approval to be switched on.

## What to write besides the summary

Things the deployment will run into go in a separate section, written in full sentences:

- Database migrations, configuration or environment variable changes, external contract changes: if there are any, say what to do and what state things are left in if it is not done; if there are none, say so in one sentence
- Any required deployment order, for example "deploy the code first, then run the migration"
- Tests or cases added in this release that can be used directly for acceptance

## Fixed sections of release notes

This repository has only the `main` branch, and a release is a `vX.Y.Z` tag on `main`. Release notes always contain:

1. A first line: `<previous version> -> vX.Y.Z, N PRs`
2. `## Changes`: the summary table, one row per PR (`| PR | Kind | Summary |`)
3. The number of files and lines added and removed (`git diff --shortstat <previous version>..origin/main`)
4. `## Deployment notes`: the items from the previous section
5. `## Test plan`: a checklist whose last item is the tag to create and the previous version

Get the PR list with `git log --first-parent --oneline <previous version>..origin/main`; do not list from memory.
