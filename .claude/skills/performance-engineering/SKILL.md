---
name: performance-engineering
description: >-
  Check performance proactively when writing, changing or reviewing production
  code in these situations, even when the user does not mention performance:
  loops over large data, database or network calls inside a loop, repeated work
  that could be batched or cached, choosing a data structure, serialization and
  parsing, concurrency and locks, synchronous calls in async code, and shared
  code called from many places. Also use it before claiming something is faster,
  estimating capacity or deciding whether to optimize. Do not load it for
  one-off initialization, configuration or text changes. For formatting, lint
  and types see code-quality-standards.
---
# Performance engineering

Among equally simple and readable options, pick the faster one; adding complexity for performance needs a measurement behind it. Performance ranks after correctness, security and simple maintainable code ([Priority order when principles conflict](../software-engineering-principles/SKILL.md#priority-order-when-principles-conflict)), except when the requirements state a performance target.

When writing new code, follow the checks below without attaching a performance analysis each time. Write it out only when there is a trade-off worth mentioning, the naive version is clearly worse, scale is a risk, or the user asks.

## Order of checks

First judge how sensitive the code is: does it run once per request, per record or per event, or only at startup? How big is the input? What happens at 10 times or 100 times that? Is it a library shared by many callers? For code that runs once at initialization, this is usually as far as you need to go.

Then check in this order; earlier items usually pay off more:

1. **Algorithm**: nested loops of O(N^2) or worse; sorting, searching, parsing or serializing repeatedly inside a loop; unexpected exponential growth. Use an index (dict, set), preprocessing or a single pass. Algorithm-level improvements come before any tuning.
2. **I/O inside a loop**: querying the database, calling an API or an RPC once per item (N+1). Batch it when the semantics allow, for example `fetch_many(ids)` instead of `for id in ids: fetch(id)`.
3. **Unnecessary work**: can it be skipped, deferred, done once, cached or stopped early? Do not recompute what the caller already has; give the common case a fast path.
4. **Data structure**: choose by access pattern (lookup, insert, iterate, sorted or not, size), not by convenience. Replace repeated linear searches with a set or dict; use an array when keys are dense and bounded.
5. **Serialization boundaries**: encoding and decoding the same data repeatedly, parsing the same JSON again, converting back and forth between several layers of DTOs and models, oversized payloads.
6. **Allocation and copying**: temporary objects, intermediate lists and dicts, string concatenation and defensive copies on the hot path. Use a generator, streaming, a view or in-place processing instead of copying the whole thing. In garbage-collected languages, look at the allocation rate, not only CPU time. Consider memory layout and preallocated capacity only when the language really gives you that control.
7. **Concurrency**: lock contention, oversized critical sections, every request queuing on one shared resource, an unbounded number of tasks or threads, no concurrency limit. The most common problem in async code is synchronous I/O on the event loop (a synchronous HTTP client or database driver, `time.sleep`): one slow call blocks every request. Do not introduce lock-free structures before contention is measured.

## Estimating and measuring

- **Estimate before you change anything**: frequency times cost per run (requests per second, records processed, database and network round trips, serializations, bytes copied). If the estimate says it is not worth it, do not add complexity.
- **Estimate capacity with Little's Law**: requests in progress = throughput x average service time. When the concurrency limit is fixed (number of workers, connection pool size), maximum throughput = concurrency limit / service time. When the arrival rate goes above that, requests start to queue, latency grows until timeouts, and timeouts become errors.
- **Measure once an optimization is not obvious**: adding a cache, changing the concurrency model, adding a custom data structure, giving up readability, or relying on runtime behavior all need a before and after benchmark, profiler output or production monitoring data before you can say they work. Until measured, "this is faster" is a Hypothesis.
- **A measurement holds only under its conditions**: write down data size, concurrency, cold or warm cache and the environment. Measure again when the conditions change. Numbers from one machine or a small load do not scale linearly to several machines or a large load; queuing, contention and cold-start costs change with load and do not show up in small measurements.

## Output

- Review findings have four levels. List P0 to P2 first and do not bury the review under P3s. The levels are shared with `security-hints`: P0 is not merged, P1 is fixed before merging or the exception is recorded:
  - `P0`: will take the service down or exhaust resources once scale arrives.
  - `P1`: likely to cause a performance problem in production.
  - `P2`: a meaningful optimization opportunity.
  - `P3`: a small optimization worth doing only if the added complexity is very low.
- Label every finding Fact or Hypothesis ([Evidence levels](../software-engineering-principles/SKILL.md#evidence-levels)). Complexity analysis and obvious I/O inside a loop are Facts; "this is the bottleneck in production" is a Hypothesis, so say which measurement would confirm it.
- For algorithm-level suggestions, give the complexity before and after.
- "N times faster" or "X% less" needs the measurement output. Without a measurement, state only the change in complexity.
- When there is no measurable risk at the current scale, say so directly: "No obvious performance problem at this scale; no optimization recommended." Do not hunt for something to optimize.
- Without information about scale, say "No scale information; this judgment is based only on the complexity visible in the code", and do not assume the code is a hot path.

## Limits

- Do not add a lot of complexity or give up readability for a small theoretical gain.
- Optimizations must keep the security invariants: permission checks, tenant conditions, input validation, TLS verification and safe deserialization all stay. The full list and how to re-verify after optimizing are in [When performance and security conflict](../security-hints/SKILL.md#when-performance-and-security-conflict).
- Changes to production resource settings and database schemas (including indexes) are suggestions only; a person reviews and applies them.

## Self-check

- Did you state an unmeasured performance claim as a Fact?
- Did you check the algorithm level first, or jump straight to tuning?
- Does every optimization that adds complexity have a measurement behind it?
- Are the findings graded P0 to P3, or are they a long list of tweaks?
- Did you assume a bottleneck without any scale information?
- Did you use a destructive production change as an optimization?

## Worked example

**Situation**: a user pastes some Python and asks you to "take a look", without mentioning performance. The code loops over `users` and, for each one, finds the matching order with `next(o for o in orders if o.user_id == user.id)`; both `users` and `orders` may reach tens of thousands of entries.

**What to do**:

- Point out that this is O(N x M) (a Fact, visible from the code) and suggest building an `orders_by_user_id` dict first, which brings it down to O(N + M).
- Say the basis is complexity analysis; without a benchmark, do not write a figure like "10 times faster".
- If the user adds that both lists really hold about ten entries: the complexity problem is still there, but at this scale there is no real risk, so lower it to `P3`.
- Do not add a cache, a worker pool or any other concurrency mechanism for a lookup problem.

**Common failures**: skipping it because the user did not mention performance; claiming an unmeasured speedup; solving a lookup problem with caching or concurrency; treating it as high priority when the scale is tiny.

## Source

Adapted from "Performance Hints" by Jeff Dean and Sanjay Ghemawat.
