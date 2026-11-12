# Research evidence and evaluations implementation plan

**Goal:** Implement the approved Part 1: inspectable evidence, shared product identities, recommendation verification, and repeatable evaluations.

**Architecture:** Extend existing JSONB tool results with additive fields; no database migration or framework replacement. Evidence records capture source text and retrieval time in application code, never trusting model-generated timestamps. Verified identity links permit shared specifications while preserving conflicts and retailer-specific reviews/offers.

**Stack:** Existing Python/FastAPI/LangGraph/PostgreSQL and HTML UI.

**Spec:** The approved Part 1 in this chat (five changes: claim evidence, consistent facts, final checks, evaluation runner, visible evidence/uncertainty).

## Constraints and decisions
- Implement in the current checkout on `codex/research-evidence-evals`; preserve untracked runtime files. No push or merge.
- Existing authorization covers implementation; reuse the approved scope without another discovery/approval interview.
- Keep legacy results readable. Legacy evidence is unverified, never silently assigned a fresh timestamp.
- No embeddings, chat, memory, extra services, or parallel model calls in this phase.
- Evaluation defaults forbid email approval; local SMTP mode is explicit and validates a loopback-only runtime before creating email cases.
- Human citation judgments remain separate from mechanical quote checks.

## Review focus
- Similar model names with different capacities must not merge.
- A valid URL with fabricated quotes must not pass.
- Conflicting sources must preserve both statements and remain uncertain.
- Rejected and impossible-budget cases are expected outcomes, not successful recommendations.
- Timed-out and pending evaluations must not inflate completion or accuracy rates.

## Task 1: Evidence and identity
- [x] Add failing tests for normalized evidence, malformed citations, conservative variant IDs and conflicts.
- [x] Add `backend/app/evidence.py`: application-owned `Evidence`, capture helper, deterministic identity helper and evidence verification.
- [x] Extend offer/spec/review/criterion outputs with additive evidence and identity fields.
- [x] Integrate source capture and shared specs into existing agents, preserve conflicts and unknowns.
- [x] Run evidence and existing agent regressions.

## Task 2: Recommendation checks and evidence display
- [x] Test model constraints at decision time and unsupported legacy facts.
- [x] Add structured verification issues, exclude failed identities/numeric constraints, expose supporting evidence on choices.
- [x] Render source excerpts, retrieval timestamps and uncertainty using DOM textContent and existing safe URL checks.
- [x] Run backend and frontend checks.

## Task 3: Evaluation runner
- [x] Test runner approval/rejection, terminal outcomes, timeouts, expected-model/budget checks, resumable output, and manual sampling.
- [x] Add `backend/app/evaluate.py` CLI, 18 labeled goals in `backend/evals/goals.json`, JSON/Markdown summaries, and deterministic manual claim samples.
- [x] Preserve run IDs and decisions incrementally; resume runs rather than silently recreating them.
- [x] Document commands, local email limitations and honest metric definitions.

## Verification and review
- [x] Run complete pytest and frontend suite; fixture services remain mocked, PostgreSQL test database isolated.
- [x] Review diff independently; fix actionable findings with regression tests.
- [x] Report actual test evidence. Do not present fixture tests as live model evaluation.

## Progress
- Initial source inspection complete. Existing quote checks cover specs, while reviews currently check only source membership. Dispatcher is sequential and saved steps use JSONB, enabling additive rollout.
- Initial delivery left changes uncommitted and unpushed as requested. The subsequent user request authorizes committing and pushing in multiple parts: backend evidence/identity, evaluations, report UI, and documentation.
- Evidence/identity and decision/UI changes implemented. Source quotes use fetched characters; provenance fields are excluded from LLM extraction schemas. Price-confirmed aliases are shared through explicit dependencies in new plans; full normalized titles plus URLs protect separate configurations.
- Evaluation runner implemented with 18 no-email cases, resumable IDs, preserved aggregate reports, separate budget/model/error counters, mechanical evidence coverage, and manual review samples.
- Independent review found two P2 issues (subset report overwrites and expanded card overlap); regression tests reproduced both and fixes pass.
- Verification: 168 backend tests passed (PostgreSQL isolated test database); 3 frontend tests passed. Real API/worker/checkpoint integration used fixture model/search data. Desktop 1280px and mobile 390px fixture report renders show no horizontal overflow or evidence/warning overlap.
- Full live-model evaluation and human factual judgments have not run. Existing decorative style detector warnings were left outside this narrow UI change.
