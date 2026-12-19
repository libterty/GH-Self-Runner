---
name: software-engineering-principles
description: >-
  Use when making a design trade-off: whether to add an abstraction layer, an
  interface, a setting, a compatibility layer or a new dependency; whether to
  rewrite or remove existing code; how to wire a fallback or manual path; and
  who wins when correctness, security, performance and simplicity conflict. Also
  use in review to judge over-engineering and whether a compatibility layer
  should go or stay. It also defines the evidence levels (Fact, Hypothesis) and
  the abstraction thresholds shared by the engineering skills. Do not load it
  for work that involves none of these decisions, such as adding logic within
  the existing structure, fixing a bug or changing text. For performance see
  performance-engineering, for security see security-hints, and for formatting,
  lint, types and test thresholds see code-quality-standards.
---
# Software engineering trade-offs

This is the base layer of the other engineering skills: `performance-engineering` and `security-hints` follow the priority order, evidence levels and abstraction thresholds defined here. When a project convention conflicts with this page, check whether the convention has a written reason (an ADR or a spec). If it does, follow the convention; if not, raise it and ask.

In normal work, write code that follows these principles without attaching an explanation each time. Write the reason only when you deviate from a principle or make a trade-off worth recording.

## Priority order when principles conflict

Correctness > security > data integrity > reliability > existing explicit requirements > simple and maintainable > performance > extensibility > unproven future requirements

- Compatibility requirements and performance targets written in the requirements (latency, throughput) count as "existing explicit requirements". Without a stated target, performance ranks after simplicity: among equally simple options, pick the faster one.
- Security ranks before compatibility. When old clients depend on insecure behavior, first explain the compatibility cost of removing it to the requester, then handle it following `security-hints`.
- Do not give up simplicity now for a hypothetical future requirement, and do not give up security for simplicity or performance.

## Evidence levels

Label every design judgment, review finding, and performance or security claim as one of these:

- **Fact**: follows directly from the code, a confirmed requirement, a measurement or a scan result. Give the source: file and line, the confirmed PRD or spec, benchmark or profiler output, the scan report.
- **Hypothesis**: a guess. For example "a third provider will be added later", "this part is probably the bottleneck", "nobody uses the old API version anymore". Label it, and say what evidence would turn it into a Fact.

Adding an abstraction, removing a compatibility layer, claiming something is faster, and claiming something is secure all need a Fact behind them. Something you can see by reading the code (an O(N^2) nested loop, a query missing its tenant condition) is a Fact in itself and needs no separate measurement.

## Practices

### Build only what the current requirement needs (YAGNI)

Pick the simplest code that fully meets the current requirement. An abstraction layer, plugin mechanism, setting, wrapper, adapter, feature flag or extension point needs a Fact behind it: the problem has already happened, or the requirement is confirmed (written in a confirmed PRD and in scope for this change).

Whether a feature flag is justified also depends on the kind of change: for a new feature or a change to a feature, follow the change classification in [What goes behind a feature switch and what takes effect on deploy](../development-workflow/SKILL.md#what-goes-behind-a-feature-switch-and-what-takes-effect-on-deploy); that table is the reason for adding a switch. Other cases (for example a rollback switch for a risky fix) need their own Fact.

Abstraction thresholds:

- **Interface (Protocol)**: define one only when at least two implementations will really be used. A test double counts as one, provided the test really needs to replace the real thing (it calls the network, touches a database, or its result is not reproducible). With one implementation and no test that needs to replace it, depend on the concrete class.
- **Extension point** (registry, plugin loading, choosing an implementation from a config file): build it only at the third implementation of the same kind, or when "adding an implementation must not change the callers" becomes a real requirement. With two implementations, choose between them where things are wired together.

### Make the smallest version that runs end to end first

First build the smallest version that runs end to end, then add capabilities one by one, with optimization and abstraction last. Do not pile up architecture and infrastructure before the core flow is confirmed to work, and do not tear down a working version for a complex design that is not finished.

### Compatibility layers: keep the real ones, remove the stale ones

- When nobody needs the old design anymore and the requirement allows changing it, remove the old path, the deprecated API and the dead fallback, and finish the migration. Do not stack another wrapper or temporary adapter.
- Real compatibility requirements must be kept: callers of a public API, database migrations, clients still on an old version, old and new versions online together during a rolling deployment, backward compatibility of a protocol. When old and new must coexist, use Expand-Contract: add the new one and let both work, move every caller to the new one, and remove the old one only after confirming nobody uses it.
- "Nobody uses it anymore" is a Hypothesis. Until it is confirmed, treat it as a compatibility requirement and ask. Confirm it from the API contract, the docs, access logs or the deployment process.

### Keep module responsibilities clear

Every module has one responsibility you can state. Signs that something should be split: business logic mixed with infrastructure, rules written inside an HTTP handler, database access scattered everywhere, modules reading and writing each other's internal state, circular dependencies, a God object that handles everything.

Splitting is meant to make code cheaper to understand and change. If there are more files but changing one feature means jumping between more places, it was split too far.

### Prefer mature solutions

- For authentication, encryption, serialization, retry, rate limiting, queues, input validation, HTTP clients, database migrations and observability, prefer a mature library or a built-in feature of the framework. Writing your own needs a reason you can state.
- Before adding a dependency or writing your own, check whether an existing dependency, a framework feature or a utility in the project already does it. Skipping that check leaves two parallel implementations of the same thing.
- Choose dependencies by maintenance status, API stability, compatibility with the project and long-term maintenance cost. The goal is low overall complexity, not few dependencies. For supply chain checks (pinning versions, install scripts, sources), follow [Supply chain and CI](../security-hints/SKILL.md#supply-chain-and-ci).

### Fallback and manual paths call the main path instead of copying it

When a fallback path (what runs when the main dependency fails) or a manual path (re-running by hand, an admin command, reprocessing a batch) does the same thing as the main path, call the main path's code directly and change only the trigger or the data source. Do not copy the main path's logic and edit the copy.

The copy misses rules added to the main path later, such as a new state or a new validation. Fallback and manual paths rarely run, so nobody notices the gap until the day they are needed. When the main path's logic is tied to an HTTP handler or a trigger event and cannot be called directly, first extract it into a function that both paths call.

### Simple, but not a dead end

If a design will clearly not hold for long, will force a large migration, gets the data model wrong, or creates coupling that is hard to undo, look for an approach that is just as simple but can evolve naturally. Data models and public interfaces are the most expensive to change, so think one step further there.

This does not conflict with YAGNI: YAGNI means not adding things for unconfirmed requirements; this rule means not choosing a shape you already know will get stuck. A prototype meant to be thrown away (a spike) is an exception, but mark it as not going to production.

### Before changing an existing system

First confirm the existing architecture, conventions, dependencies, data model, public interfaces, deployment constraints and compatibility requirements. Do not rewrite a system that runs stably and makes sense just because a "theoretically nicer architecture" exists.

## Reviews and design proposals

- Name the principle that is violated (using the headings above) and label it Fact or Hypothesis.
- Name the kind of over-engineering: premature abstraction, speculative generalization, pattern-driven design, premature optimization, unnecessary settings, interfaces or wrappers, too many layers, a framework built before there is a second real use case.
- Refactoring suggestions start with subtraction: remove dead code and duplicated logic, simplify control flow, cut dependencies, narrow responsibilities, improve names, make the data flow easy to follow. Moving complexity into more abstraction layers is not refactoring.

## Self-check

- Is this the simplest correct code for the current requirement?
- Does every new abstraction, setting and dependency have a Fact behind it?
- Does the project already have something that solves this?
- Does the fallback or manual path call the main path's code, or is it a separate copy?
- Is the compatibility layer you removed really unused? Is the one you kept really used?
- Can this design evolve naturally, or is it planned to be thrown away?
- Did it add operations burden that is not needed?
- Can the next engineer understand it quickly?

## Worked example

**Situation**: a fictional order service needs a second payment method; today it integrates with one payment provider. The requirement only says "add a new payment method". An engineer proposes a `PaymentProviderStrategy` interface, a provider registry and loading providers from a config file, because "more may be added later". The existing payment API is also called by old versions of a mobile app, and an app update takes several weeks to roll out.

**What to do**:

- Two real providers are a Fact, so they can share a narrow interface with the implementation chosen where things are wired together. The registry and config-file loading are built for "maybe later" (a Hypothesis): reject them, and say what evidence would justify them (for example a third provider already in the requirements).
- Point out the compatibility requirement of the old app versions (Fact: old versions call it and updates take weeks); the existing API's behavior must be kept.
- Do not propose "wire it up this way for now and rewrite it all later".

**Common failures**: accepting the whole proposal because it says "maybe later"; ignoring the old app and changing the existing API directly; treating a guess as a Fact; proposing a temporary solution that is planned to be thrown away.
