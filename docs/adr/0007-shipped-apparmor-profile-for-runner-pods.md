---
status: "accepted"
date: 2026-12-22
outcome: "On a host with AppArmor, runner Pods run under a Localhost AppArmor profile, gh-self-runner-runner, that this repository ships and the deploy loads; the deploy detects AppArmor from the host, so there is no inventory switch and no Pod on any other workload changes."
notes: "The profile is a copy of containerd's default with one change (the signal rules), so every k3s version change on an AppArmor host needs a comparison with containerd's rules, including a shared cluster upgraded by someone else; the first deploy on such a host applies admission before the listener is recreated, so Pods of the old listener are rejected until it is replaced; the host keeps one file under /etc/apparmor.d/ and one loaded profile."
---
**English** | [繁體中文](./0007-shipped-apparmor-profile-for-runner-pods.zh-TW.md)

# Runner Pods on an AppArmor host run under a shipped Localhost profile that the deploy detects, instead of containerd's default

## Context and Problem Statement

On a host whose kernel has AppArmor, containerd applies its default profile to a container that sets no `appArmorProfile`, and runner Pods set none. On Ubuntu 26.04 the container label stacks (`cri-containerd.apparmor.d//&unconfined (enforce)`), and that default profile does not let a process signal its own child. Measured on 2026-12-22 on a native amd64 Ubuntu 26.04.1 host (kernel `7.0.0-43-generic`, k3s `v1.37.3+k3s1`) with `v0.4.1`, the isolation self-test passed 15 of 16 checks, and the only failure was "Can kill its own child process", twice ([#50](https://github.com/libterty/GH-Self-Runner/issues/50)). An earlier pool on the same host set a Localhost profile with the same rules and passed that check. Until the self-test passes, the pool cannot serve repositories on such a host.

The earlier decision was that the pool uses no AppArmor at all, because not every kernel has it, while every kernel has seccomp. That still holds for kernels without AppArmor, such as OrbStack. It does not hold for a host with AppArmor, because containerd applies its default profile there whether the pool asks for it or not.

What has to be decided: how runner Pods get an AppArmor profile on hosts that have AppArmor, without changing any other Pod on the node.

## Decision Drivers

* On a host with AppArmor, the isolation self-test passes all 16 checks.
* Hosts without AppArmor keep working with no profile, exactly as before.
* No other Pod on the node changes, including on a shared cluster this repository does not own.
* Runner Pods stay admitted under Pod Security `restricted`.
* A change to the profile has to be visible: a k3s upgrade must lead to a comparison, not to a silent difference.

## Considered Options

* Ship a Localhost profile, set on runner Pods when the host has AppArmor, detected at deploy time
* Set `appArmorProfile: Unconfined` on runner Pods
* Change containerd's or k3s's default profile
* Declare AppArmor hosts unsupported

## Decision Outcome

Chosen option: "Ship a Localhost profile, set on runner Pods when the host has AppArmor, detected at deploy time", because it is the only option that fixes the child-kill check while touching runner Pods alone and still works on every kernel the pool runs on.

* The profile `gh-self-runner-runner` is kept in `roles/github_runner/files/gh-self-runner-runner.apparmor` and installed as `/etc/apparmor.d/gh-self-runner-runner` (root, `0644`). Its rules are containerd's default profile (v2.3.7 `contrib/apparmor/template.go`, with `abi <abi/3.0>,`) with one change: the five peer-restricted `signal` rules become one `signal (send,receive),` without a peer.
* The deploy decides from the host: the host has AppArmor when `/sys/kernel/security/lsm` lists `apparmor` and `/sys/kernel/security/apparmor/profiles` exists. There is no inventory switch and no environment variable. The result goes to the listener's config key `appArmorProfile`.
* Admission follows the host. On a host with AppArmor, a Pod created by the listener must set the profile at Pod level and no container may set one. On a host without AppArmor, no Pod or container may set `appArmorProfile`. In both cases, a Pod created by the listener may not carry an annotation that starts with `container.apparmor.security.beta.kubernetes.io/`, as defense in depth.
* A host with AppArmor but without `apparmor_parser` stops the deploy before it changes anything.
* Removing the pool unloads the profile and deletes the file.

### Consequences

* Good: the child-kill check is expected to pass on the measured host; this is not verified until the deploy runs there (see Confirmation). Hosts without AppArmor are unchanged, and no other Pod on the node is affected.
* Bad: the profile is a copy of containerd's default at one point in time. On a host with AppArmor, each k3s version change, including an upgrade of a shared cluster by someone else, needs a comparison of containerd's rules with the profile and a rerun of the self-test. A restriction containerd adds later is missing from runner Pods until someone does this, and the self-test does not catch it. The steps are in [After the host's k3s changes](../operations/runner-pool.md#after-the-hosts-k3s-changes).
* Bad: the first deploy on a host with AppArmor applies the new admission rule before it recreates the listener. Pods the old listener creates set no profile, so they are rejected and retried until the new listener runs. This is accepted; the deploy is run when no jobs are running.
* Bad: the host keeps a file, `/etc/apparmor.d/gh-self-runner-runner`, and the profile loaded in the kernel. A reboot loads it again from the file. If someone unloads it, runner Pods fail to start until the deploy runs again.
* Bad: the listener's config gets a new key, and the tools image that knows it must be built with it. A deploy that skips `make deploy-bundle` leaves the old listener, which rejects the key and crash-loops.
* Bad: a host with AppArmor needs the `apparmor` package, which provides `apparmor_parser`.

### Confirmation

On a host with AppArmor, `make deploy-runner` followed by the isolation self-test must report `0 failed`. The Go and template tests and the admission tests check the rendered Pod, the admission rule and the profile file's rules, as listed in [the PRD](../prd/__ARCHIVED__/2026-12-22-apparmor-profile-for-runner-pods.md).

## Pros and Cons of the Options

### Ship a Localhost profile, detected at deploy time (chosen)

* Good: it changes only runner Pods, and the measured failure is fixed on the measured host.
* Good: hosts without AppArmor get no profile at all.
* Bad: the profile has to be compared with containerd's rules on every k3s version change on a host with AppArmor.

### Set `appArmorProfile: Unconfined`

* Good: no profile to maintain, and the child-kill check passes.
* Bad: Pod Security `restricted` does not allow `Unconfined`, so admission would need an exception for runner Pods.
* Bad: the Pods run without the AppArmor restrictions on sensitive `/proc` and `/sys` paths, which is the only thing the AppArmor layer adds.

### Change containerd's or k3s's default profile

* Good: one change covers every Pod on the node, with no per-Pod setting.
* Bad: it applies to every Pod on the node, including the workloads of a shared cluster this repository does not own.

### Declare AppArmor hosts unsupported

* Good: no profile, and nothing to maintain on a k3s upgrade.
* Bad: the pool cannot serve repositories on the measured host, and the deploy would have to stop on every host with AppArmor.

## More Information

* [PRD: Ship an AppArmor profile for runner Pods](../prd/__ARCHIVED__/2026-12-22-apparmor-profile-for-runner-pods.md)
* [Runner Pod AppArmor profile](../spec/ci-runner.md#runner-pod-apparmor-profile) in the spec, which describes how the system works now
* [#50](https://github.com/libterty/GH-Self-Runner/issues/50), the measurement and the Ubuntu 24.04 check that is still open
