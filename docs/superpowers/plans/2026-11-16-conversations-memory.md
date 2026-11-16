# Part 3: conversations, revisions, and local preferences

Approved scope: follow-up questions over saved research, confirmed requirement changes,
selective evidence reuse, and explicit local preference memory. Preserve earlier results.
No commits or pushes as part of implementation.

## Implementation

- Add migration 0010 for chat turns, requirement revisions, a versioned local profile,
  and run context. Keep migration additive.
- Persist idempotent chat requests; select verified saved evidence and render its quotes.
  Missing evidence remains unknown. Chat does not execute research tools.
- Store proposed requirement snapshots. Confirmation atomically creates one linked run;
  rejection leaves research unchanged. The child still needs normal plan confirmation.
- Reuse only evidence for matching product identities within freshness limits:
  specs seven days, reviews one day. Research candidates, ratings, and prices afresh.
- Snapshot optional preferences at run creation. Explicit current requirements win.
  Allow editing and clearing the single local profile with optimistic version checks.
- Add chat, revision review/history, parent navigation, and preference controls to the
  current interface without changing its visual identity.

## Verification

Use isolated PostgreSQL test databases rebuilt from migrations, mocked model providers,
backend integration tests, and Node frontend tests. Check linked run planning uses the
confirmed snapshot and preserves the original recommendation. Live LLM quality and
shopping benchmarks require separate real runs; fixture tests do not establish metrics.
