**English** | [繁體中文](./README.zh-TW.md)

# Operations

`docs/operations/` holds procedures to follow step by step: deploying, operating the shared pool, and finding and fixing faults. Readers may be following them under pressure, so every step says how to tell whether it worked.

## Find the page for your task

| What you need to do | Page and section |
| --- | --- |
| Deploy a host for the first time | The [quick start](../getting-started/) |
| Deploy the new version after a merge | [`deploy.md`](deploy.md#redeploy-after-a-merge) |
| Rerun only k3s, the observability stack or the shared pool | [`deploy.md`](deploy.md#rerun-one-part) |
| Remove what this repository installed from a host | [`deploy.md`](deploy.md#remove) |
| A deployment stopped or the result looks wrong | [`troubleshooting.md`](troubleshooting.md#find-your-symptom) |
| The pool's listener does not start, a PAT stopped working, or the host is going down | [`runner-pool.md`](runner-pool.md#fall-back-to-github-hosted) first, then [`troubleshooting.md`](troubleshooting.md#find-your-symptom) |
| CI queues longer than usual, or a pool alert fires | [`troubleshooting.md`](troubleshooting.md#find-your-symptom) |
| Routine check of the pool | [`runner-pool.md`](runner-pool.md#check-health) |
| Replace the pool's GitHub PATs | [`runner-pool.md`](runner-pool.md#rotate-the-pats) |
| Run another repository's CI on the pool, or take it off | [`../getting-started/onboard-a-repository.zh-TW.md`](../getting-started/onboard-a-repository.zh-TW.md) |
| Tag a release on main | [`../contributing/release.zh-TW.md`](../contributing/release.zh-TW.md) |
| Split one feature into several stacked PRs | [`../contributing/stacked-prs.zh-TW.md`](../contributing/stacked-prs.zh-TW.md) |

## Pages

| Page | When to use it |
| --- | --- |
| [`deploy.md`](deploy.md) | Deploying the host from a Mac (only `local` today): redeploy after a merge, rerun one part, verify, Memory QoS, removal, moving to another environment |
| [`runner-pool.md`](runner-pool.md) | The shared pool: deploy and upgrade, check health, change concurrency, store and replace PATs, the isolation self-test, fallback, removing everything |
| [`troubleshooting.md`](troubleshooting.md) | Symptoms, causes and fixes for deployment and the shared pool, and when to stop |

## Writing a new procedure

Follow the `runbook` skill; the skeleton is `.rulesync/skills/runbook/template.md`. Deployment and operations procedures go in this directory, first-time setup in [`../getting-started/`](../getting-started/), and development and collaboration conventions in [`../contributing/`](../contributing/).

Explanations meant to build understanding go in [`../concepts/`](../concepts/), not here.
