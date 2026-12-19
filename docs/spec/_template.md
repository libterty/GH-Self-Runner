<!--
  Copy this file when you add a spec. Name the copy after the feature area in kebab-case, for
  example `ci-runner.md`. Every spec is English, plus a `.zh-TW.md` translation with the same
  structure.
  Sections are not fixed: keep the ones the page needs and delete the rest. Use `###` headings
  named after the thing the reader is looking for, without numbers.
  Delete every HTML comment and every angle-bracket placeholder before you commit.
-->

# <Feature area>

<One paragraph: what this page covers and where the system boundary is.>

<Second paragraph: what this page does not cover and where that lives. For example: operating steps are in [`../operations/`](../operations/), decisions are in [`../adr/`](../adr/).>

## Overview

<What the system does, in a few sentences, for a reader who has no context.>

## Key terms

<!-- Only the terms specific to this page. Link everything else to ../concepts/glossary.md. Use one name per thing across the whole page. -->

| Term | Meaning |
|---|---|
| <term> | <Definition and scope. List every allowed value; do not write "etc.".> |

## How it works

### <The thing the reader is looking for>

<Describe what the system actually does. One paragraph covers one thing; more than five lines usually means two things stuck together. Write real values, not "a suitable value".>

| <Column> | <Column> |
|---|---|
| <value> | <value> |

* **<Constraint name>**: <State the behavior in a plain sentence>. It **MUST NOT** <the one thing that is really easy to get backwards>. <What happens if someone does.>

<!-- Things that fail silently (the tests stay green and the service looks fine, but the result is wrong) get a bold full sentence that says what goes wrong. At most one MUST per sentence. -->

> **<If you change A you must change B>: <the cause and effect>. If they drift apart, <what breaks>, and nothing reports an error.**

### <A feature that is not live yet>

<!--
  Put the planned tag on the first line of the section body, never in the heading: removing the
  tag later would change the heading's anchor. The format is fixed because
  scripts/docs-governance-spec.sh matches it: `[planned: YYYY-MM-DD-slug]`, where the slug is
  the PRD file name without `.md`. Use the same tag in the .zh-TW.md page. For a single list item
  or sentence, put the tag at its end. When a section belongs to several PRDs, list several tags.
  Example of the first body line: `[planned: YYYY-MM-DD-slug]`
-->

<Write the current behavior first, then "Target behavior:" and the target.>

## Configuration

<Key values with their defaults. Link to the full table instead of copying it.>

## Contracts

### <Interface, object or file name>

<Cluster objects, files on the host, events, labels, or an API. Name the owner of each one.>

| Name | Kind | Owner |
|---|---|---|
| <name> | <kind> | <role or component that owns it> |

## Limitations

<What this page cannot promise, and why.>

## Verification status

<!-- Say what was checked and how. "Not verified" means nobody ran it, "Static review only" means it was inferred from reading the code, "To be confirmed" means the check is still open and you say how to do it. -->

* **Locked by tests**: <what the tests pin down, with the test names>
* **Verified on `<environment>`**: <what was run for real>
* **Not yet verified**: <what is unknown>
