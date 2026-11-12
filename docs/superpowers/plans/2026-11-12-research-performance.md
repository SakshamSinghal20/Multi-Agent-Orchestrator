# Research performance and targeted follow-up implementation plan

**Goal:** Implement the approved Part 2: measure bottlenecks, reuse fetched evidence, bound web concurrency, and investigate important missing/conflicting specs.

**Architecture:** A run-scoped runtime provides a bounded, expiring in-memory cache, context-aware timing and network concurrency. Existing audit events persist per-worker invocation measurements; an additive metrics API and evaluator reports summarize work without claiming measured live speedups. Specs can make at most two targeted follow-ups per invocation, each for one important missing/conflicting criterion, with a shared elapsed-time budget and sequential model calls.

**Spec:** The Part 2 explanation approved in this chat. Chat, preference memory and framework replacement remain outside scope.

## Constraints
- Extend the current Part 1 branch, preserving local runtime files. No commits or pushes in this implementation turn.
- No Redis, new runtime dependencies, migrations or parallel local model calls.
- Cached text retains the fetch timestamp; excerpts are selected after full-page cache retrieval.
- Failed/empty responses are not permanent cache entries. Cache scope ends when the worker invocation ends; restart recovery continues to use saved evidence.
- Browser concurrency 1; network concurrency at most 3. Store listings expire after 60 seconds, search after 120, general page text after 300.
- Follow-up limits: at most 2 searches and 2 extra model calls, 60 seconds to start additional operations. Individual in-flight operations retain existing network/model timeouts; no claim of forcibly interrupting a model call.
- Missing evidence remains unknown. Additional sources never silently erase conflicting observations.

## Review focus
- Cached evidence must not acquire a new retrieval time or leak across runs.
- Duplicate concurrent requests must coalesce; failed loads must release waiters.
- Single-store failures must not suppress other store results.
- Follow-up budgets must include initial unknown/conflicting targets and stop scheduling at the deadline.
- Aggregate timing must not double-count cumulative snapshots or mistake parallel operation time for wall time.

## Task 1: Cache and concurrency runtime
- [x] Test expiry, singleflight, failures, isolation, context propagation and source timestamp preservation (RED/GREEN).
- [x] Add runtime.py; integrate search/page caching in web.py and one-at-a-time browser rendering in stores.py.
- [x] Use bounded ordered concurrency for retailer searches, and cache timestamped listing results for 60 seconds.

## Task 2: Timing and evaluation
- [x] Test persisted success/failure timings, worker pickup and user approval waits, legacy metrics absence.
- [x] Instrument model calls and worker invocations; persist additive audit measurements without changing run state semantics.
- [x] Add read-only metrics endpoint and summarize durations/caches/follow-ups in evaluation reports.
- [x] Add baseline-comparison report for the same labeled goals; metrics are null when unavailable.

## Task 3: Bounded follow-up research
- [x] Reproduce missing/conflicting important spec cases with deterministic tests.
- [x] Search for targeted primary specifications, read relevant result pages, validate extracted quotes with Part 1 checks and merge evidence without losing conflicts.
- [x] Enforce search/model/elapsed caps and preserve explicit unknowns.

## Task 4: Integration, review and docs
- [x] Run the complete backend/frontend suite and API/worker fixture integration.
- [x] Run a deterministic comparison experiment for request counts/concurrency; label it fixture-only, not a live model speedup.
- [x] Independent review, regression fixes, README and evaluator guide updates.

## Progress
- Implementation authorized by the user after the Part 2 explanation; reuse that approved design rather than opening another discovery interview.
- Delegated the independent runtime/web cache task via the applicable parallel-agent skill. All agent tests use separate PostgreSQL test databases.

- Verification: 202 backend tests and 3 frontend tests passed. Fixture tests cover real API/worker checkpoints, nonnegative persisted metrics on success/failure, alias evidence timestamps, follow-up limits/repairs/deadline/conflicts, concurrency and cache reuse. Controlled retailer fixture: two stores queried twice require 4 fetches outside a session and 2 within one cached session.
- Independent review identified rejection timing being falsely marked incomplete; RED/GREEN regression fixed PLAN_REJECTED and STEP_REJECTED reporting. Worker-produced terminal outcomes drain final metrics within a bounded grace period; incomplete measurements remain null.
- Documentation and evaluator comparison CLI updated. No live LLM benchmark or human citation review ran. Initial delivery was uncommitted; the subsequent user request authorizes committing and pushing Part 2 in four parts: retrieval runtime, follow-up research, timing/reporting, and documentation.
