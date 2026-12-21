**English** | [繁體中文](./README.zh-TW.md)

# Documentation

This is the documentation home of GH-Self-Runner. Find a page by what you want to do, or browse by directory. What the project is and how to try it are in the [repository README](../README.md).

## Find a page by task

| What you want to do | Where |
|---|---|
| Check what the host, the served repositories and the Mac need | [`getting-started/requirements.md`](./getting-started/requirements.md) |
| Deploy the `local` environment for the first time | [`getting-started/quick-start.md`](./getting-started/quick-start.md) |
| Add a repository to the shared pool, or remove one | [`getting-started/onboard-a-repository.md`](./getting-started/onboard-a-repository.md) |
| The commands for adding one repository on `local`, in order | [`getting-started/onboard-a-repository-checklist.md`](./getting-started/onboard-a-repository-checklist.md) |
| Redeploy a host from the Mac, rerun one part, remove everything | [`operations/deploy.md`](./operations/deploy.md) |
| Run the shared pool day to day: health checks, concurrency, upgrades, rotating PATs, falling back | [`operations/runner-pool.md`](./operations/runner-pool.md) |
| A deployment stopped, the pool misbehaves, or an alert fires | [`operations/troubleshooting.md`](./operations/troubleshooting.md) |
| Understand how the shared pool works and why jobs queue | [`concepts/architecture.md`](./concepts/architecture.md) |
| Look up an inventory or host setting | [`configuration/inventory.md`](./configuration/inventory.md) |
| Look up a shared pool setting: repositories, concurrency, Pod resources, images | [`configuration/runner-pool.md`](./configuration/runner-pool.md) |
| Look up an observability setting: Loki, Grafana, Alloy | [`configuration/observability.md`](./configuration/observability.md) |
| Find where each secret lives and how it reaches the host | [`configuration/secrets.md`](./configuration/secrets.md) |
| Look up a domain term, the words to avoid, and its Chinese name | [`concepts/glossary.md`](./concepts/glossary.md) |
| Check exactly how a component behaves today | [`spec/`](./spec/README.md) |
| Find out why something was built this way | [`adr/`](./adr/README.md) |
| Find out how to contribute: questions, issues, pull requests | [`CONTRIBUTING.md`](../CONTRIBUTING.md) |
| Set up a development machine, run the tests and checks | [`contributing/development.md`](./contributing/development.md) |
| Write or translate a doc page | [`contributing/documentation.md`](./contributing/documentation.md) |
| Open an issue and pick labels | [`contributing/issues-and-labels.md`](./contributing/issues-and-labels.md) |
| Cut a release | [`contributing/release.md`](./contributing/release.md) |
| Split one feature into stacked pull requests | [`contributing/stacked-prs.md`](./contributing/stacked-prs.md) |

## Directories

| Directory | What it holds |
|---|---|
| [`getting-started/`](./getting-started/) | First steps |
| [`concepts/`](./concepts/) | Architecture and terms |
| [`configuration/`](./configuration/) | Variables, defaults and secrets |
| [`operations/`](./operations/README.md) | Steps for deploying and operating, and troubleshooting |
| [`spec/`](./spec/README.md) | How the system works today (the source of truth) |
| [`adr/`](./adr/README.md) | Why it was decided this way at the time |
| [`prd/`](./prd/README.md) | What one change must do, and when it counts as done |
| [`contributing/`](./contributing/) | Development, releases and collaboration conventions |
| [`images/`](./images/) | Images used by the docs (shared by both languages) |

## Languages

English is the source. Each page has a Traditional Chinese translation next to it, named `<page>.zh-TW.md`, and a change to one language must change the other in the same pull request; `make docs-check` enforces this. Domain terms are translated as listed in the [glossary](./concepts/glossary.md#translation-table). PRDs and templates are English only.
