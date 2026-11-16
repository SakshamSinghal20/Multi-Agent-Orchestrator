# Part 4 verification

Scope: account isolation, comparisons, run controls, email previews, and deployment configuration.

Verified suites: **266 backend tests and 31 frontend tests passed**.

## Checks performed

- Backend integration suite uses real PostgreSQL and migrations, with model/search/SMTP fixtures.
- Frontend DOM suite covers comparison provenance, session transitions, cancellation,
  stale responses, and exact email approval.
- Desktop (1440px) and mobile (390px) browser fixtures exercise the complete page module,
  comparison scrolling, and email approval; no page overflow or JavaScript errors.
- Upgrade an isolated database from 0010 to 0012, downgrade to 0010, and upgrade again.
  An existing completed run remains intact throughout.
- Compose configuration validates. Local development database is at revision 0012.
- Separate read-only reviews cover API ownership/sessions/quotas, email/runtime/deployment,
  and frontend data contracts and asynchronous behavior.

## Review corrections

Regression tests cover switching runs while cancellation is pending, canonical retailer
aliases in comparisons, and logout/login while an earlier account's poll is pending.

## Limits

Docker Desktop's Linux engine is unavailable, so the image build and running container
stack were not verified. No external deployment, live LLM evaluation, or live purchase
workflow was run. Fixture test success does not establish recommendation accuracy.

Cancellation is cooperative: it preserves saved findings and prevents later tool attempts.
It cannot stop an external request already running or recall a reserved SMTP delivery.
