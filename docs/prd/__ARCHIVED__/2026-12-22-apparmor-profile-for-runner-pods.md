---
status: "implemented"
---

# PRD: Ship an AppArmor profile for runner Pods on hosts that have AppArmor

## 1. Background and goals
- Pain: on a host whose kernel has AppArmor, containerd applies its default profile to runner Pods, because the Pod sets no `appArmorProfile` ([`docs/spec/ci-runner.md#runner-pod-isolation`](../../spec/ci-runner.md#runner-pod-isolation)). On Ubuntu 26.04 the container label stacks (`cri-containerd.apparmor.d//&unconfined (enforce)`), and a job cannot kill its own child process: a test that cancels or times out a child fails with `PermissionError` or waits for the full timeout.
- Evidence: measured on 2026-12-22 on a native amd64 Ubuntu 26.04.1 host (kernel `7.0.0-43-generic`, k3s `v1.37.3+k3s1`) with `v0.4.1`: the isolation self-test failed only "Can kill its own child process", twice, and every other check passed ([#50 comment](https://github.com/libterty/GH-Self-Runner/issues/50#issuecomment-7936883520)). An earlier pool on the same host set a `Localhost` profile on runner Pods and did not hit this.
- Why now: the pool cannot serve repositories on that host until the self-test passes.
- Goal: on a host with AppArmor, every runner Pod runs under a profile this repository ships, and the isolation self-test passes all 16 checks. On a host without AppArmor, nothing changes.

## 2. Non-goals
- Not doing: verifying Ubuntu 24.04 or other AppArmor releases (stays in #50, together with #61).
- Not doing: changing containerd's or k3s's default AppArmor profile; it applies to every Pod on the node, and on a shared cluster this repository does not own it.
- Not doing: `appArmorProfile: Unconfined`; Pod Security `restricted` rejects it.
- Not doing: a profile for the listener or the reconcile Pod; neither kills child processes, and both keep containerd's default.
- Not doing: an inventory switch for AppArmor; the deploy detects it from the host (D17 keeps "no per-environment switch").
- Not doing: SELinux hosts.
- Not doing: changing seccomp; runner Pods stay on `RuntimeDefault`, and admission keeps allowing only that value.
- Not doing: changing the self-test template; it already has the child-kill check.

## 3. Requirements

The profile is named `gh-self-runner-runner` and lives at `/etc/apparmor.d/gh-self-runner-runner`. Its rules are containerd's default profile (`cri-containerd.apparmor.d`) with two changes: `signal (send,receive),` without a peer restriction, and `ptrace (trace,read,tracedby,readby) peer=gh-self-runner-runner,`. A runner Pod has its own PID namespace, so signals reach only processes in that Pod.

"The host has AppArmor" means: `/sys/kernel/security/lsm` lists `apparmor` and `/sys/kernel/security/apparmor/profiles` exists.

| Given | When | Then | Fallback |
| :--- | :--- | :--- | :--- |
| The host has AppArmor and `apparmor_parser` | `make deploy-runner` (present) | Installs the profile file (root, `0644`), loads it with `apparmor_parser --replace --write-cache` when the file changed or the profile is not in `/sys/kernel/security/apparmor/profiles`, then sets `appArmorProfile` to `gh-self-runner-runner` in the listener's config | Loading fails: stop before the listener's config, the admission rule or any Pod changes, and print the `apparmor_parser` output |
| The host has AppArmor but no `apparmor_parser` | `make deploy-runner` | Stop before any change, saying to install `apparmor` (the package with `apparmor_parser`) | None; nothing has changed |
| The host has no AppArmor | `make deploy-runner` | Installs no file, loads nothing, sets `appArmorProfile` to empty | None |
| The profile is installed and loaded, and the file is unchanged | `make deploy-runner` again | The profile tasks report `ok`, not `changed`; the listener is not restarted for it | None |
| `appArmorProfile` in the listener's config is not empty | The listener creates a runner Pod | The Pod sets `securityContext.appArmorProfile: {type: Localhost, localhostProfile: gh-self-runner-runner}` at Pod level, and its container sets none | The kubelet cannot apply it (profile not loaded, for example after someone unloaded it): the Pod fails to start and goes through the existing retry and `pod_retries_exhausted` path; rerunning `make deploy-runner` loads it again |
| `appArmorProfile` is empty | The listener creates a runner Pod | The Pod sets no `appArmorProfile` (the current Pod) | None |
| The host has AppArmor | Any Pod the listener creates reaches admission | Admission allows it only when the Pod-level `appArmorProfile` is `Localhost` with `localhostProfile: gh-self-runner-runner`, and no container sets `appArmorProfile` | Rejected with a message naming the rule |
| The host has no AppArmor | Any Pod the listener creates reaches admission | Admission rejects a Pod or container that sets `appArmorProfile` | Rejected with a message naming the rule |
| The host rebooted | Runner Pods are created | The profile is loaded again at boot from `/etc/apparmor.d/` by the host's AppArmor service | Not loaded: same fallback as the "kubelet cannot apply it" row |
| Two deploys run against the same host at once | Both reach the profile tasks | Not supported, the same as every other task of `deploy_runner.yml`; no extra handling for the profile | None |
| The pool is removed (`make remove-runner`) | The removal reaches the host files | Unloads `gh-self-runner-runner` with `apparmor_parser --remove` when it is loaded, then deletes the file; the existing removal of the older `ci-runner` profile stays | The host has no AppArmor interface: skip the unload and only delete the file if it exists |
| k3s on an AppArmor host changes version (upgraded by this repository's `deploy_k3s.yml` or, on a shared cluster, by whoever owns it) | The administrator follows the operations step "After the host's k3s changes" | They compare the rules of the profile containerd generates (`cri-containerd.apparmor.d`) with `gh-self-runner-runner` minus the two changes, rerun the isolation self-test, and open a pull request when the rules differ | The rules differ and nobody updates the profile: runner Pods keep the old rules; the self-test still catches a check that breaks, but not a new restriction containerd added |
| The listener's config has an unknown key | The listener starts | Unchanged: it stops with `parse config` (the new key `appArmorProfile` is added to the known keys) | None |

## 4. Scope of change
- Spec: [`docs/spec/ci-runner.md`](../../spec/ci-runner.md): the "System calls" row and the AppArmor paragraphs of "Runner Pod isolation", "Configuration" (the new listener key), "Verification status"; [`docs/spec/k3s-host.md`](../../spec/k3s-host.md): the host files the pool installs and removes (line about "The shared pool puts no files on the host").
- ADR: a new ADR in [`docs/adr/`](../../adr/) recording "use a shipped Localhost AppArmor profile where the host has AppArmor, detected at deploy time", replacing the "No AppArmor" reasoning in the spec.
- Operations: [`docs/operations/troubleshooting.md`](../../operations/troubleshooting.md): the `PermissionError` row now says to check that the profile is loaded. [`docs/operations/runner-pool.md`](../../operations/runner-pool.md): a new section "After the host's k3s changes" with the compare-and-self-test step, linked from [`docs/operations/deploy.md`](../../operations/deploy.md) where k3s is upgraded (both languages).
- Code: `roles/github_runner/files/gh-self-runner-runner.apparmor` (new), `roles/github_runner/tasks/present.yml`, `roles/github_runner/tasks/absent.yml`, `roles/github_runner/templates/ci-listener.yaml.j2`, `roles/github_runner/templates/ci-runner-admission.yaml.j2`, `ci-scheduler/internal/config/`, `ci-scheduler/internal/kube/pod.go` and `ci-scheduler/internal/kube/testdata/runner-pod.golden.json` (plus a second golden for the profile case), `tests/`.

## 5. Acceptance criteria
- [ ] On a native amd64 Ubuntu 26.04 host with AppArmor, after `make deploy-runner`, `runner-selftest.yml` reports `Checked 16 items, 0 failed`.
- [ ] On that host, `/proc/self/attr/current` in a runner job prints `gh-self-runner-runner (enforce)`.
- [ ] On that host, the runner Pod's `/proc/self/status` shows `Seccomp: 2`, and `keyctl(KEYCTL_GET_KEYRING_ID, KEY_SPEC_SESSION_KEYRING, 0)` returns `-1 EPERM`.
- [ ] On `local` (no AppArmor), `make deploy-runner ENV=local` ends with `failed=0`, `/etc/apparmor.d/gh-self-runner-runner` does not exist, the runner Pod spec has no `appArmorProfile`, and `runner-selftest.yml` reports `0 failed`.
- [ ] A second `make deploy-runner` on the AppArmor host reports the install and load tasks as `ok`.
- [ ] On a host where `/sys/kernel/security/lsm` lists `apparmor` and `apparmor_parser` is missing, `make deploy-runner` fails before the first task that changes the host, and the play recap shows `changed=0`.
- [ ] A Go test: with `appArmorProfile` set, the rendered runner Pod equals the profile golden file; with it empty, it equals the current golden file.
- [ ] Admission tests: with the profile configured, a Pod with no `appArmorProfile`, with `Unconfined`, with `RuntimeDefault`, or with `Localhost` naming another profile is rejected, and a container-level `appArmorProfile` is rejected; without the profile, a Pod with any `appArmorProfile` is rejected.
- [ ] A test asserts the profile file contains `signal (send,receive),` and `peer=gh-self-runner-runner`, and contains the `deny` rules of containerd's default profile listed in the test.
- [ ] After `make remove-runner` on the AppArmor host, `gh-self-runner-runner` is not listed in `/sys/kernel/security/apparmor/profiles` and `/etc/apparmor.d/gh-self-runner-runner` does not exist.
- [ ] `docs/operations/runner-pool.md` and its `.zh-TW.md` have the section "After the host's k3s changes" with the command that prints the rules of the `cri-containerd.apparmor.d` profile on the host, the comparison with `gh-self-runner-runner`, and the self-test; `docs/operations/deploy.md` links to it.
- [ ] Spec, ADR, troubleshooting and the admission and `pod.go` comments describe the same behavior.

## 6. Open questions
- None

## Note from align-spec (2026-12-22)
Everything in this PRD is built (#97, #98) and was verified on a native amd64 Ubuntu 26.04 host ([#50 comment](https://github.com/libterty/GH-Self-Runner/issues/50#issuecomment-7941378078)). Where the result differs from the text above, the spec describes what is there:
- The profile has one change from containerd's default, the `signal (send,receive),` rule. The `ptrace ... peer=gh-self-runner-runner,` rule is containerd's own rule with this profile's name, not a second change.
- Ubuntu 26.04 stacks the container label, so `/proc/self/attr/current` in a runner job prints `gh-self-runner-runner//&unconfined (enforce)`; `/sys/kernel/security/apparmor/profiles` lists `gh-self-runner-runner (enforce)`.
- On the second deploy the install task reports `ok` and the load task is skipped, because the profile is already loaded.
- Not run on a real host: a host with AppArmor but without `apparmor_parser`, and `apparmor_parser` failing to load the profile. Both are covered by `tests/test_runner_apparmor.py` only. `Seccomp: 2` was not re-read after the fix; `keyctl` still returned `EPERM`.
