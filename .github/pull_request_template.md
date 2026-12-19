<!--
Title: <type>(<scope>): <subject>, in English, imperative mood, no trailing period.
-->

## Related

<!-- Issues, PRD, related PRs. Write "None" if there are none. -->

## What changed

<!-- Start with one sentence on what this PR does. For complex changes, add the details a reviewer needs. -->

## How verified

<!-- Commands you ran and their results. For anything only verifiable after deployment (permissions, external services, cold start), say whether you verified it. -->

- [ ] `make check` passes locally
- [ ] No secrets, tokens, PATs, host addresses or personal data in the diff
- [ ] English docs and their zh-TW translations are updated together
- [ ] Items that need verification on a real host are listed under Deployment notes

## Deployment notes

<!-- Changes to host paths, new required inventory values, which playbook to rerun after merge (bundle.yml, deploy_k3s.yml, deploy_observability.yml, deploy_runner.yml or site.yml), and whether values read by served repos changed (scale set names, runner Pod environment variables, templates under examples/consumer-workflows/). Write "None" if there are none. -->
