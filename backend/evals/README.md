# Evaluation runner

Run from `backend` with the existing API and worker running:

```powershell
..\.venv-qa\Scripts\python.exe -m app.evaluate --output eval-results
..\.venv-qa\Scripts\python.exe -m app.evaluate --case laptop-impossible --output eval-results
..\.venv-qa\Scripts\python.exe -m app.evaluate --manual eval-results/manual_claims.csv
```

The pack contains 18 independent labels across laptops, phones, headphones, mixers and shoes, including named products, an impossible INR 1 budget and plan rejection. Labels are authored expectations, not copied from model output. Every goal explicitly forbids email. The runner confirms research plans sequentially with `expected_version`, rejects the rejection case, refetches after 409 conflicts, and never approves a side-effect pause. Plans containing `notify.email` are blocked before confirmation.

Each case JSON saves the run ID immediately after creation, full run/plan/events snapshots, outcomes, checks and invocation timing. Reusing the output directory resumes saved IDs; changed labels require a fresh directory. The default polling timeout is 1800 seconds and applies per invocation; timing accumulates across resumes. An API-create response lost before the run ID arrives cannot be recovered automatically: inspect server runs before retrying. Use one runner per output directory. `--timeout` and `--interval` control polling; HTTP requests have a separate 30-second timeout.

`summary.json` and `summary.md` distinguish workflow completion, recommendation count (pick plus every runner-up), expected failures, expected rejection, expected absence of recommendations and unexpected outcomes. Constraint checks compare saved requirements and every choice against independently labeled budgets and named models. Missing prices under a labeled budget fail. Unknown denominators are null, never 100%. A completed workflow with no recommendation is not a successful recommendation case. An impossible-budget failure is expected only when the saved run error matches its authored failure-reason pattern. Other failures remain unexpected; an empty completed run remains unverified rather than successful. Inspect matched errors too: pattern matching is not proof of the reason.

`manual_claims.csv` samples unique saved evidence records deterministically using `--seed` (default 42), up to 30 records. Review the saved quote, source text and URL, then enter `supported`, `unsupported` or `uncertain` in `judgment`; leave untouched samples blank. Existing judgments are preserved on resume; newly available claims append until the 30-record cap. An empty initial sample can grow. Given the same sequential case order and seed, selection is deterministic; use a fresh output directory for a new sample. `--manual` computes accuracy only over supported/unsupported judgments and separately counts uncertain records. Claim evidence coverage counts each nonunknown spec and each review pro/con once in agent.specs/agent.review outputs, checking product and claim binding with valid_evidence. Decision repetitions do not inflate it. Mechanical quote coverage separately measures nonempty URLs and literal quote containment in saved source text; it does not establish source reliability, claim truth, or coverage of all prose claims. The human sample is not a claim of overall product accuracy.

No live run, overnight run, email, SMTP send, or human accuracy assessment is performed by unit tests. Email coverage remains a separate manual local-only exercise: verify the API/worker runtime is loopback, inspect actual configured SMTP host and recipient, use a local SMTP capture service and local-only recipient, then explicitly approve that single test email. The current health endpoint cannot prove SMTP routing. Do not use this default runner for email tests.

Tests use `httpx.MockTransport` and an isolated database selected before pytest loads fixtures:

```powershell
$env:TEST_DATABASE_URL='postgresql+psycopg://orchestrator:local-dev-only@127.0.0.1:5433/orchestrator_eval_test'
.\.venv-qa\Scripts\python.exe -m pytest backend/tests/test_evaluate.py -q
```

Summaries refresh after each case and on Ctrl+C. Completed recommendation cases are counted separately from compliant successful recommendation cases and individual choices. Subset invocations merge compatible saved case results from the current goal pack, preserving the aggregate summary; stale labels require a fresh output directory. Reports use sorted case IDs. Median terminal run wall time uses saved API created_at/updated_at, while cumulative polling seconds sum runner invocations. Zero denominators remain null. Case IDs must be unique safe filenames; timeouts must be positive and intervals nonnegative.

Budget and model violation counts include every pick and runner-up and have explicit choices-checked denominators. Over-budget finite positive offers, invalid/missing prices, model mismatches and saved-requirement mismatches are reported separately. Zero checked choices means unmeasured; a zero violation count alone is not a passing rate.

## Performance and saved-baseline comparison

Persisted `WORKER_METRICS` events provide one snapshot per worker invocation, deduplicated by `session_id`. Reports sum operation calls, seconds, errors, and cache counters. Worker wall seconds sum invocation durations; nested/concurrent operation categories do not add up to wall time. Pickup delay is separate. Legacy metrics remain null, with measured-case counts exposing partial coverage.

User wait seconds count completed plan-save to confirm/reject and approval-request to step-approve/reject intervals; open waits have no assumed duration. Terminal wall time includes operator waits, while worker wall time excludes them. Specs follow-up attempted/resolved counts and status totals come from `agent.specs` results rather than duplicate audit events. Resolution rate does not establish factual accuracy.

Regenerate comparisons without live API calls:

```powershell
..\.venv-qa\Scripts\python.exe -m app.evaluate --report-only --output eval-results-after --baseline eval-results-before
```

`--baseline PATH` also works with a normal evaluation invocation and writes `comparison.json` and `comparison.md`. Matching requires case ID, goal, and every `expected_*` label to agree; missing or changed baseline cases are excluded explicitly. Per-case comparisons distinguish terminal wall time from worker wall/pickup/user wait times and include constraints, bound evidence coverage, and follow-up resolution. Relative improvement is a fraction, positive when improved, and null unless both values are measured and positive. Manual factual accuracy stays unmeasured; read human judgments separately with `--manual`. Existing manual samples and subset/resume merging remain intact. Reports make no live speedup claims without measured matching runs.
