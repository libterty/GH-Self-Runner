---
name: report
description: >-
  Write or rewrite investigation, measurement and comparison reports under
  docs/reports/: latency investigations, cost analyses, comparisons of options
  or models, load tests, stability tests, incident reviews. Use when the user
  says "write it up as a report", "record this investigation", "this report is
  hard to follow" or "make a version of the findings for the customer", or when
  you are turning the results of a measurement into a document. Operating steps
  learned during an investigation go into a runbook (runbook); the current
  system goes into a spec (align-spec); decisions go into an ADR (adr-madr).
---
# Writing reports

A report records **the conclusions one investigation reached under one set of measurement conditions**. Readers did not take part in the investigation and will use its conclusions to make a decision, so they first check whether the numbers can be trusted and then decide what to do.

What sets it apart from other docs is time: a spec describes the current state and keeps being rewritten; a report is tied to a point in time and a set of conditions, and **goes stale but is not revised**. So the measurement conditions must be traceable and the boundaries clear, and what was not measured must be said, or readers assume it was.

Reports are written in the local `docs/reports/` and **never committed**: `.gitignore` blocks that directory, so it stays on the writer's computer. Conclusions that others need go into a spec, an ADR or a page under `docs/operations/`; refer to the report by its date and conclusion, never by a link into `docs/reports/` (other clones do not have those files). Use the `_template.md` and `README.md` in your local `docs/reports/` for the skeleton and index; if they do not exist, build them from the sections on this page.

Write reports in English by default.

## What belongs in a report

- An investigation: the cause of a symptom, and which possibilities were ruled out
- A measurement: measured latency, cost, throughput or stability, and how to read it
- A comparison: two or more options under the same conditions, with a recommendation
- A review: whether a capability is really in place today, answered item by item

**Operating knowledge** learned along the way (query syntax, troubleshooting steps) goes into a page under `docs/operations/`; the report keeps only conclusions and evidence.

## One file or a directory

| What the report has | Path |
| --- | --- |
| Only text, tables and conclusions | `docs/reports/YYYY-MM-DD-<topic>.md` |
| Raw data, charts, or a PDF to produce | `docs/reports/YYYY-MM-DD-<topic>/README.md` |

In a directory, raw data goes into `data/` and charts into `charts/`. **The data files must be able to reproduce the numbers in the report**; shipping only the summary table means nobody can verify it.

The date in the file name is **the day the investigation finished**. The topic is kebab-case; when it concerns a specific environment, put the environment first so `ls` separates them.

When done, add a row to `docs/reports/README.md` and fill in the "Still valid" column.

## Two kinds of readers, and what each version may contain

| | Internal | External (customers, other teams) |
| --- | --- | --- |
| Accounts, resource identifiers | Actual values | Only what is needed to interpret the results |
| Internal ticket numbers, PR numbers, names | Yes | No |
| What was ruled out and the dead ends | Yes; that is why the conclusion can be trusted | Condensed into one section |
| Table of contents and PDF | Not needed | Needed, with `md-to-pdf` |
| Content that was not measured for real | Marked | Marked |

For an external reader, write a separate copy that holds only the sections they need. To produce a PDF, `md-to-pdf` needs numbered sections and a `## Contents` section to fill in page numbers, while the report's four `##` sections are not numbered: save a separate copy for the PDF with numbers and a table of contents, and leave the original `.md` unchanged.

## Writing rules

**Structure**

- **The four `##` sections are fixed**: `## Conclusion`, `## Measurement conditions`, `## Findings` and `## What this report does not cover`. Do not add, remove or rename them. They may be followed by `## Related` and, in the external version, `## Appendix: <name>`.
- **`###` headings are not numbered**; name them after what the section answers: "The time goes to the connection pool, not the code", "Cache hit rate is not the cause", "No rate limiting happened". Refer to report sections by heading.
- The title says in one sentence what was investigated and what the answer is, not just the topic.
- Right under the title comes a summary table with six fixed rows: period, environment, data source, sample, related items, and conditions under which the conclusion no longer holds.
- One paragraph covers one thing.

**Wording**

- No emoji or icons. **Results that used to be shown as icons become words** ("All three checks answered item by item: passed"), without losing weight. Icons that appear in a program's actual output are copied as they are, so readers can search for the line on their own screen.
- Emphasis is bold only, at most once per paragraph.
- No exaggeration; the numbers are enough. Qualify conclusions ("on this set of questions", "measured in this environment"), and do not write "proves" or "solves"; without evidence under the same conditions, a comparison says "reaches the same level", not "exceeds".
- Values that were converted or extrapolated are labeled "converted" or "extrapolated", separate from measured values.
- Plain, direct sentences, no filler.

**Reader first**

- **Keep conclusions and evidence apart.** `## Conclusion` holds only the results and the numbers that support them; reading that section is enough to decide. Derivations, what was ruled out and item-by-item data go into `## Findings`.
- Every conclusion says **what to do because of it, or what no longer needs doing**. A statement with no consequence for action is only an observation.

## Content requirements

**Every number traces back to measurement conditions.** The basis of measurement is in `## Measurement conditions`; individual numbers are annotated only when their basis differs. When one report uses two bases (for example "time per call" and "time the user actually waits"), say how they differ.

**Others can rerun the measurement.** Write out the queries, scripts, criteria and exclusion rules, and why anything was excluded. "1,316 records (test traffic excluded)" is more credible than "1,316 records".

**A measurement holds only under its conditions.** Numbers measured on one machine or at low traffic do not scale linearly to several machines or high traffic: queuing, cold starts and contention appear only under load.

**State when the conclusion stops holding.** Fill in each item of "conditions under which the conclusion no longer holds" in the summary table: a new version, a changed setting, a change in traffic pattern, a vendor changing quotas. If you cannot fill it in, you usually do not yet know what this measurement depends on.

**Write down the boundaries.** `## What this report does not cover` is required: what was not measured, not verified, deliberately excluded, or could not be found at the time.

**Say when you are unsure.** Write "Not verified" for what was not run for real, "Static review only" for what was inferred from reading code, and "To be confirmed" for what is still open. Keep inference and measurement apart so that whoever cites it later knows it was not measured.

## Checklist after writing

- [ ] The four `##` sections are complete and not renamed, and `###` headings are not numbered
- [ ] The title says in one sentence what was investigated and the answer
- [ ] The summary table has all six rows, including the conditions under which the conclusion no longer holds
- [ ] `## Conclusion` alone is enough to decide, and every conclusion has a consequence for action
- [ ] Every number traces back to measurement conditions, and different bases are explained
- [ ] The measurement conditions include the queries or scripts, and exclusion rules give their reasons
- [ ] `## What this report does not cover` has content
- [ ] What was not measured for real is marked
- [ ] No emoji; results are written as words
- [ ] For a report directory, `data/` reproduces the numbers in the report
- [ ] The external version has no internal ticket numbers, PR numbers or account structure
- [ ] It is added to the local `docs/reports/README.md`, and relative links point to files that exist; the report is not committed

## Maintenance

- **A report is a historical record and is not overturned in place.** When a conclusion is disproved or superseded by an implementation, add a "Later progress" note at the top that points to the new report or spec, and keep the original text. Changing the original leaves the runbooks and PR discussions that cite it with nothing to compare against.
- When a conclusion stops holding, update the "Still valid" column in `docs/reports/README.md`; that is the reader's first filter for whether it can still be used.
- When rewriting the text of an existing report, do not change the facts; when section numbers are removed, change every reference to those numbers into a heading reference in the same change. If the `.md` changes and a PDF exists, produce the PDF again.
