**English** | [繁體中文](./README.zh-TW.md)

# GH-Self-Runner

A shared pool of self-hosted GitHub Actions runners. Ansible installs k3s on a Linux host over SSH from a Mac, deploys a listener, ephemeral runner Pods and an availability probe into the `ci-runners` namespace, and adds Alloy, Loki and Grafana for events, alerts and dashboards. Images are bundled on the Mac and imported into k3s airgap-style, so the host never pulls from a registry.

The English documentation is being written. Until it lands, the full README is in Traditional Chinese: use the language switch at the top of this page.
