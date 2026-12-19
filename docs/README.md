**English** | [繁體中文](./README.zh-TW.md)

# Documentation

This is the documentation home of GH-Self-Runner. Find a page by what you want to do, or browse by directory. What the project is and how to try it are in the [repository README](../README.md).

## Find a page by task

| What you want to do | Where |
|---|---|
| Add a repository to the shared pool, or remove one | [`getting-started/onboard-a-repository.zh-TW.md`](./getting-started/onboard-a-repository.zh-TW.md) |
| Deploy a host from the Mac, rerun one part, remove everything, fix a failed deploy | [`operations/deploy.zh-TW.md`](./operations/deploy.zh-TW.md) |
| Run the shared pool day to day: health checks, concurrency, upgrades, rotating PATs, falling back | [`operations/runner-pool.zh-TW.md`](./operations/runner-pool.zh-TW.md) |
| Understand how the shared pool works and why jobs queue | [`concepts/architecture.zh-TW.md`](./concepts/architecture.zh-TW.md) |
| Look up a domain term, the words to avoid, and its Chinese name | [`concepts/glossary.md`](./concepts/glossary.md) |
| Check exactly how a component behaves today | [`spec/`](./spec/README.md) |
| Find out why something was built this way | [`adr/`](./adr/README.md) |
| Open an issue and pick labels | [`contributing/issues-and-labels.zh-TW.md`](./contributing/issues-and-labels.zh-TW.md) |
| Cut a release | [`contributing/release.zh-TW.md`](./contributing/release.zh-TW.md) |
| Split one feature into stacked pull requests | [`contributing/stacked-prs.zh-TW.md`](./contributing/stacked-prs.zh-TW.md) |

## Directories

| Directory | What it holds |
|---|---|
| [`getting-started/`](./getting-started/) | First steps |
| [`concepts/`](./concepts/) | Architecture and terms |
| [`operations/`](./operations/) | Steps for deploying and operating, and troubleshooting |
| [`spec/`](./spec/README.md) | How the system works today (the source of truth) |
| [`adr/`](./adr/README.md) | Why it was decided this way at the time |
| [`prd/`](./prd/README.md) | What one change must do, and when it counts as done |
| [`contributing/`](./contributing/) | Development, releases and collaboration conventions |
| [`images/`](./images/) | Images used by the docs (shared by both languages) |

## Languages

English is the source. Each page has a Traditional Chinese translation next to it, named `<page>.zh-TW.md`, and a change to one language must change the other in the same pull request; `make docs-check` enforces this. Domain terms are translated as listed in the [glossary](./concepts/glossary.md#translation-table). Pages that are still only in Chinese, and so still link to `.zh-TW.md` files from English pages, are listed in [`.i18n-pending`](./.i18n-pending). PRDs and templates are English only.
