**English** | [繁體中文](./playbook.zh-TW.md)

# PRD question list

The `create-prd` skill asks these questions when it creates a PRD. There are two stages: first get the requirements clear, then review the boundaries and exceptions.

## 1. Requirements discovery

How to ask:

- Ask at most 2–3 questions at a time, and wait for the answers before going on.
- Skip any question the user's opening message already answered.
- When an answer is vague, ask a follow-up instead of guessing.

The seven core questions:

1. **Goal**: what does this change achieve? Say it in one sentence.
2. **Users**: who uses it, and in what situation? Describe concrete people and situations, not demographics.
3. **Pain point**: where are things stuck today? Describe only the problem, not a solution yet.
4. **Timing**: why now? A deadline, a commitment, or other work blocked on it?
5. **Success criteria**: how is it measured? Give a baseline, a target and the method of measurement.
6. **Scope**: how far does this change go, and what is **explicitly out of scope**?
7. **Impact and dependencies**: which modules, APIs, tables or external systems does it touch? Which existing PRDs, specs or ADRs does it depend on?

## 2. Boundary review

How to ask:

- Go deep on 1–2 areas at a time.
- Every item needs a clear answer or is explicitly marked "out of scope". Write the results back into the PRD's "Open questions" or "Non-goals".

Areas to review:

1. **Error handling**: how does the system respond to unexpected input, a missing resource, an interrupted operation or a concurrency conflict?
2. **Upstream and downstream**: has any affected service been missed? What is the call order, and what is the fallback when a call fails?
3. **Permissions and data isolation**: who can access it? Can anyone exceed their permissions or read another tenant's data? At which layer are credentials checked?
4. **Compatibility**: does existing data need migrating? Will existing API callers or old clients break?
5. **Acceptance criteria**: can every criterion be quantified or written as a test?
6. **Non-goals**: which neighboring feature is most likely to be assumed part of this change? Exclude it explicitly.
