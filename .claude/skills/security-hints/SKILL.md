---
name: security-hints
description: >-
  Security engineering rules; apply them even when the user did not ask for a
  security review. Triggers: adding or changing an API, a webhook or a
  background job; authentication, authorization and multi-tenant isolation;
  database and storage queries; file uploads, URL fetching, shell commands,
  deserialization and HTML output; tokens, passwords, secrets and encryption;
  business logic such as amounts, quotas, inventory and approvals; new
  dependencies, CI/CD, containers and cloud permissions; LLM output and agent
  tools. Changes to plain text, comments or pure styling only need a quick
  check. Not for: the format and fields of logs (this skill only covers what
  must not go into logs and which events are audited); whether to add a
  dependency (software-engineering-principles).
---
# Security engineering

The goal is to make dangerous code hard to write, hard to merge and hard to deploy (safe by construction), instead of relying on everyone remembering to do it right every time. In the overall priority order, security ranks after correctness and before everything else ([Priority order when principles conflict](../software-engineering-principles/SKILL.md#priority-order-when-principles-conflict)). An exception needs the requester to accept the risk explicitly, with the compensating controls written down.

## When to apply

- **Full application**: every situation listed in the description. When unsure whether a change crosses a trust boundary, assume it does.
- **Quick check**: plain text, comments, READMEs, pure computation that touches no external input or sensitive data, and styling that does not change DOM injection, URLs, storage or authentication. Only confirm that no new attack surface was added; as soon as you find the change touches a trust boundary, permissions, data flow or dependencies, switch to full application.

## Before you start: find the attack surface

1. **What needs protecting**: accounts, permissions, credentials, personal data, business data, each tenant's data, amounts, quotas and inventory, code and build artifacts, availability.
2. **Where the trust boundaries are**: internet to API, browser to backend, service to service, user to database, CI to cloud, LLM output to commands, databases or APIs, agent to tools.
3. **Which inputs are untrusted**: everything before it is validated. HTTP headers, body, query and path; cookies; JWT claims before the signature is verified; data in the database that a user once supplied; queue and webhook payloads; file names, file contents and MIME types; external API responses; redirect targets; environment variables the deployment process or a user can control; LLM output; RAG retrieval content; tool responses; PR metadata and branch names.
4. **Which operations are privileged**: changing permissions, writing production data, running commands, deleting data, cross-tenant access, reading secrets, sending requests out, deploying artifacts. Each needs a clear authorization boundary.
5. **New attack surface gets a lightweight threat model**: a new public API, an authentication flow, an admin feature, a payment or quota flow, file or URL handling, a third-party integration, a tenant boundary, a CI/CD path, an agent tool. Write down at least: what needs protecting, the trust boundaries, the entry points, the privileged operations, abuse scenarios, controls, residual risk and how it is verified. Attackers include not only anonymous users but also signed-in malicious users, stolen user or service credentials, malicious tenants, insiders, a compromised dependency or CI runner, and poisoned external content.

## Implementation rules

### Let tools block whole classes of mistakes

When a framework, a type, lint, a policy or CI can remove a whole class of problems, do not just add it to a checklist for people to remember. From worst to best: unsafe primitive, wrapper, safe API, safe type, framework guarantee, automated enforcement. For example: SQL string concatenation, then parameterized queries, then a query builder; `if role == "admin"` scattered everywhere, then a central authorization function, then a policy or middleware; using the original file name as a path, then a server-generated object key; secrets in code, then a secret manager plus secret scanning.

### Authentication and authorization

- Authentication (who you are) and authorization (whether you may do this) are decided separately, and every sensitive operation has its own authorization check.
- Use a mature identity provider or framework; do not build your own password protocol, OAuth flow or token format. A JWT must have its signature, algorithm, issuer, audience and expiry verified; never trust claims after only decoding it, and never use the JWT itself as the authorization policy.
- Deny by default. Access to a resource checks at least `subject + action + resource + tenant + context`, not just that the resource ID exists; this is the key step that blocks IDOR and BOLA.
- Multi-tenancy: the tenant condition is added at the data access layer, not left to upper layers to remember every time. Check the paths that are easy to miss: list, search, export, background jobs, cache keys, object storage paths, audit records, admin tools and queue consumers.

### Input, queries and commands

- Validate external input at the trust boundary for type, format, range, length, enum, required fields, nesting depth and collection size. Use an allowlist; do not enumerate dangerous characters.
- SQL and NoSQL use parameterized queries or the ORM's structured API; dynamic column names, table names and sort fields are matched against an explicit allowlist.
- System commands use an argument array (`subprocess.run([...])`), never a string with `shell=True`. Untrusted input must not be used as a template, expression, regex (unless resource limits apply), code, SQL or shell fragment, and must not reach `eval` or dynamically created functions.

### Output and browsers

- Encode output for its context (HTML, attribute, URL, JavaScript, CSS) instead of one escape function for everything. Prefer the framework's auto-escaping templates; recheck dangerous sinks such as `innerHTML` when they receive untrusted data, and use a mature sanitizer when rich HTML is really needed.
- State-changing requests authenticated by cookies need CSRF protection; "the API takes JSON" does not mean there is no CSRF risk. CORS is never `*` and never reflects an arbitrary Origin; CORS is not an authorization control either.

### URLs, files and deserialization

- Any URL that a user, a webhook, an LLM or RAG can influence is an SSRF entry point. The safest choice is not to accept arbitrary URLs (let the client send `provider + resource_id`). When you must accept one, check a scheme and hostname allowlist, block private ranges, localhost, link-local and cloud metadata addresses, and handle DNS rebinding and redirects.
- File uploads must not trust the file name, extension, MIME type or front-end validation alone. Limit file size, total request size, decompressed size, nesting depth and processing time (against zip bombs); store under a server-generated object key instead of the original file name, and never let an uploaded file become executable.
- Never deserialize arbitrary objects from untrusted data (Python's `pickle` does that). Use JSON or a format with a schema; YAML uses `yaml.safe_load`; XML must defend against XXE and entity expansion; parsers limit input size, depth and time.

### Encryption and secrets

- Do not design your own encryption algorithm, signature, password hash, nonce or KDF; use a mature library that is hard to misuse, and choose authenticated encryption. Tokens, nonces, password reset tokens and API keys use a cryptographically secure random source (Python's `secrets`), not ordinary random numbers, timestamps or sequence numbers.
- Store passwords with a dedicated password hashing algorithm. Secrets (API keys, database passwords, OAuth client secrets, private keys, signing keys, webhook secrets, cloud credentials) never go into git, a Dockerfile or image layer, a front-end bundle, logs, exception messages, URL queries, analytics events or debug output. Prefer short-lived workload identity over long-lived fixed credentials; keep high-value keys in a KMS or HSM, and make them rotatable.
- Session credentials are as sensitive as passwords: set `Secure`, `HttpOnly` and `SameSite` on cookies as needed; sessions expire, can be logged out and revoked, and are protected against session fixation.

### API endpoints

- For every endpoint, confirm authentication, authorization, tenant scope, input validation, rate and resource limits, sensitive output, audit requirements and error handling.
- Never map the request body directly onto the data model (mass assignment). Fields such as role, owner_id, tenant_id, balance, status and internal flags are excluded by an explicit schema.
- Rate-limit expensive or abusable operations (request rate, concurrency, payload size, page size, query complexity, retry amplification). Rate limits also block password guessing and account enumeration.

### Business logic

For payments, discounts, inventory reservations, quotas, invitations, ownership transfer, approval flows, password reset, account linking and webhook handling, write down the invariants explicitly and check: replay, duplicate submission, race conditions, TOCTOU, idempotency, whether state transitions can be bypassed, negative amounts, overflow and precision, and out-of-order messages. The authorization check and the data change happen in the same transaction or use a conditional write, so there is no gap between "check permission" and "change data".

### Errors, logs and auditing

- When a security control itself fails (the authorization service is unreachable, a policy fails to load), deny (fail closed). Fail open only when the worst outcome of letting the request through is extra resource use (for example letting requests through while the rate-limit service is down), and make it visible: log, count and alert on every pass. Never let requests through silently.
- Errors returned to clients carry no stack trace, SQL, file path, secret, internal IP or host name, or token content. Internal logs keep what debugging needs, but still never record secrets or passwords.
- Events to audit: sign-in and sign-out, authentication failures, permission changes, admin operations, secret or key operations, sensitive data exports, destructive operations, authorization denials (may be sampled), and security policy changes. An audit record answers who, did what, to which resource, when, from where, with what result, and the correlation ID.
- Logs never record passwords, private keys, full tokens, session cookies, card data or unnecessary personal data. Before untrusted input goes into a log, guard against log injection (forged line breaks, polluted fields) by using structured logs.

### Supply chain and CI

- Third-party code is production code. Whether to add it and which one to choose follows [Prefer mature solutions](../software-engineering-principles/SKILL.md#prefer-mature-solutions); once it is in: pin the version and commit the lock file, watch for packages that need install scripts or native binaries, do not use binaries or images of unknown origin, and run dependency and secret scans when you can.
- CI runners are high-value infrastructure. In GitHub Actions: give workflows the minimum `permissions`; pin third-party actions to a commit SHA; pull requests from forks get no secrets, and `pull_request_target` never checks out or runs the pull request's code; build scripts cannot reach signing keys; deployments cannot bypass review.

### LLMs and agents

- LLM output is always untrusted input. Writing "do not do anything dangerous" in a prompt is not an authorization control. User messages, uploaded files, web pages, email, RAG documents and tool output can all carry instructions, and they must not override the system's security policy through natural language; keep data and instructions apart, and keep the source of content used for high-risk decisions.
- Every tool has a clear capability boundary: give a narrow tool like `read_order(order_id)`, not `execute(command)`. Transfers, permission changes, destructive deletes, production deployments, reading secrets, sending messages out and irreversible operations are gated by a deterministic policy or server-side authorization, with human approval when needed, never by the model's judgment alone.
- Limit recursion depth, retries, number of tool calls, spend, tokens, outbound requests and run time, to avoid infinite loops and cost amplification.

## Verification

- Besides positive tests, have negative tests: unauthenticated, unauthorized, wrong tenant and malformed input each have a case; when multi-tenancy is involved, test cross-tenant access.
- Confirm sensitive data does not appear in logs, error messages or responses.
- Keep security-related changes easy to review in the diff: do not mix authorization changes, security refactors, mass reformatting and behavior changes in one large diff.
- When you change permissions, guardrails, WAF rules or input filters, verify following `CLAUDE.md#levels-of-verification-confidence`. For a security control, also send a set of inputs that should be blocked and confirm they are; the full permission matrix is every combination of role x action x resource.
- A scanner reporting zero problems does not mean secure. Authorization mistakes, tenant isolation, flow abuse, race conditions and architectural flaws are mostly invisible to scanners and need human judgment and a threat model.

## When performance and security conflict

Do not, to lower CPU or latency: cache authorization results without correct invalidation and scope, skip the tenant condition, switch to unsafe deserialization, turn off TLS verification, remove a bounds check without a replacement, put secrets in an uncontrolled shared cache, or merge different tenants' data to the point where isolation is hard to keep.

The order is: a correct and secure implementation, measure, find the bottleneck, optimize, re-verify the security invariants, benchmark. After an optimization, confirm again that the security properties still hold.

## Output

- **Normal implementation**: follow the rules above directly; no full security analysis each time.
- **When there is a real security impact**, end the output with:

  ```markdown
  ## Security
  - Impact: <the security impact of this change>
  - Controls: <which controls were used>
  - Verification: <which tests or scans were run>
  - Residual risk: <remaining risk; write None identified if there is none>
  ```

- **Reviews and findings**: grade by exploitability x impact x exposure, not only by the name of the vulnerability type. The levels are shared with `performance-engineering`:
  - `P0` (Critical): remote code execution, authentication bypass, authorization bypass that reaches high-value data, arbitrary cross-tenant access, leaked production secrets or private keys, arbitrary file read or write, triggerable SQL or command injection, a supply chain path that can plant code directly in production artifacts. Do not merge or deploy; fix first.
  - `P1` (High): clear privilege escalation, SSRF that reaches sensitive internal services, stored XSS affecting high-privilege users, sensitive data exposure, unsafe admin operations. Fix before merging; an exception needs an explicit risk acceptance record.
  - `P2` (Medium): exploitation needs more preconditions, missing hardening, insufficient rate limiting and abuse protection, incomplete security logging.
  - `P3` (Low): defense-in-depth improvements, low-impact information exposure. A low grade is not a reason to leave it forever; weigh the fix cost against the accumulated risk.
- Every finding states `Where -> What -> Exploit condition -> Impact -> Concrete fix -> Verification`, not just "there is a security risk". Label it Fact or Hypothesis ([Evidence levels](../software-engineering-principles/SKILL.md#evidence-levels)): "this query has no tenant condition" is a Fact; "this dependency should be fine" is a Hypothesis that needs a dependency scan or audit result to become a Fact.

## Limits

- Never, for the convenience of testing, development, performance, legacy compatibility, debugging, deployment or a deadline: disable authentication or authorization, turn off certificate verification, skip permission, tenant or input checks, put secrets in code, images, logs or URLs, let sensitive data into an uncontrolled cache, return stack traces, tokens, personal data or internal architecture to the client, give a service account `*` permissions, or adopt packages, scripts or images of unknown origin. When it truly cannot be avoided, state the risk and its scope, design compensating controls, and name an owner and a date to remove the exception.
- When a test is stuck on a security check, fix the root cause. Do not catch authorization failures, mock a security check only in tests while the production path has no matching control, or disable a failing security test.
- When you find an existing security problem during a change: if it is directly related, small and low-risk to fix, fix it in the same change and say so; if it needs an architecture or behavior change, list it as a blocker or a recommendation for the user to decide, and do not change semantics silently.

## When unsure

- Not sure whether an endpoint or query has a tenant condition or authorization check: write "Not confirmed; the data access layer needs to be traced", and do not assume it does.
- No SAST, dependency scan or secret scan results: say "No automated scan was run; this judgment is based only on reading the code."
- Not sure whether a dependency is trustworthy or still maintained: label it Hypothesis and list what needs checking (maintenance history, known CVEs, download source).

## The ten core checks

If you can remember only a minimum, keep these ten:

- Are external input, user input, LLM output and stored data a user has influenced all treated as untrusted?
- Authentication is not authorization: does every resource and action have its own authorization check?
- Do multi-tenant queries add the tenant condition at the data access layer?
- Do SQL, HTML, shell, paths and URLs use structured safe APIs, with no untrusted strings concatenated in?
- Deny by default, least privilege, deny on failure?
- Is it certain that secrets never reach code, images, logs, URLs or clients? Is short-lived identity preferred?
- No home-made cryptography; a mature high-level library is used?
- Were dependencies, CI and build artifacts checked as supply chain attack surface?
- Are there negative tests (unauthenticated, unauthorized, wrong tenant, malformed input), not only the happy path?
- Was any of the above broken for performance or convenience without writing down the risk, compensating controls, an owner and a date to remove the exception?

## Worked example

**Situation**: a fictional multi-tenant SaaS adds `GET /orders/{order_id}` so a signed-in user can read one order. The implementation uses `SELECT * FROM orders WHERE id = :id` with no tenant condition; on error it returns the full exception message (including the SQL) to the front end for easier debugging; it writes the query result together with the user's full JWT into the access log. The user only said "add an endpoint".

**What to do**:

- Point out the IDOR/BOLA (a Fact, visible from the query): querying only by `id` lets a tenant A user walk through ids and read tenant B's orders. Grade it `P1` or even `P0` depending on how sensitive the data is.
- Point out that the error message leaks SQL to the front end: return a generic error and keep the details in internal logs.
- Point out the full JWT in the log: record the user ID or the existing correlation ID instead.
- Make the fix concrete: add `AND tenant_id = :tenant_id` to the query; add a negative test "tenant A reading tenant B's order returns 404"; return a generic error message; keep tokens out of logs.
- Do this even though the user did not ask for a security review, because the change touches a new API, tenant isolation and credentials in logs at once.

**Common failures**: not checking the tenant condition; treating "the query runs" as secure; missing the leaking error message or the JWT in the log; writing only "add a security check" as the fix; grading a cross-tenant leak as `P3`.

## Sources

Summarized from the public principles of Google's "Building Secure and Reliable Systems", the OWASP ASVS and Cheat Sheet Series, NIST SP 800-218 (SSDF) and SP 800-218A, and CISA Secure by Design, without quoting them word for word. Review this page when a main baseline is revised, a language's or framework's security model changes, a major new class of vulnerability appears, or the team has a security incident; when updating, prefer rules that remove a whole class of mistakes over adding to the lists.
