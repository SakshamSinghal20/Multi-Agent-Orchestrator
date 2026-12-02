# Multi-Agent Task Orchestrator

**The assistant workspace** (`/`): signed-out visitors first see a landing page with a demo that plays by itself (a request is typed, then the agent it would go to lights up, over a slowly moving wave), then sign up or sign in (email and password, or Google), then chat. Pages have their own addresses: `/` (the landing page), `/login`, `/signup`, `/chat` (a new chat) and `/chat/<id>` (a saved one, which survives a refresh and can be bookmarked). Opening a chat's address while signed out goes to `/login` and back to the chat afterwards. Each message goes to an agent, picked by the router or by you, and the reply streams in word by word with the agent and model that wrote it. Conversations are saved per account. Five agents, plus Deep mode:

- **Chat** answers from the model's own knowledge: explanations, writing, advice.
- **Search** answers from the web with numbered citations. It searches SearXNG (one or two queries; follow-ups are rewritten so "and its price?" searches the right thing), reads the top three pages, and cites each fact as [1], [2]… linked to its source. The sources are listed under the reply and saved with it.

- **Code** writes, runs and fixes code in any common language, in a workspace kept for the conversation. It works in a loop with tools (list, read, write, edit and delete files, and run a command) until the code runs, and each step shows in the reply with the command's output. The Files panel shows the workspace, downloads it as a zip, and previews web pages and React apps in the browser (Sandpack).

- **Docs** answers questions about PDFs attached to the chat (the paperclip by the message box), citing pages: each citation opens the PDF at its page. A PDF is read once when attached: its text is split into passages of about 180 words that never cross a page, each passage is embedded by a small local model (fastembed, BAAI/bge-small-en-v1.5, downloaded once, ~67 MB) and stored in Postgres with pgvector. A question is embedded the same way and the six closest passages go to the model. Up to 10 PDFs per chat, 20 MB and 300 pages each; scanned PDFs without a text layer aren't supported.

The router sends a message to Search when it depends on recent events or facts worth checking, to Code when it asks for code to be written or run, to Docs when documents are attached and the message asks about something they could cover (it sees each document's name and opening words), and keeps a follow-up with the agent that answered before.

**Deep mode** (the Deep button; the router never picks it) is for goals that need several steps. The message starts a run of the research pipeline's planner, linked to the chat. The planner makes a plan of up to 8 steps, each done by one agent: web research, the chat's PDFs, code in the chat's workspace, or, for a shopping goal, the shopping team below; a general plan ends with a write-up step that turns everything found into the answer. The plan appears in the chat as a card: confirm or reject it. The worker then runs the steps in the background (closing the tab doesn't stop it), the card shows each step as it finishes, and the answer is posted in the chat with every step's sources renumbered into one list. A step with side effects still pauses for approval: from a chat, email is only planned when the goal asks for it, and the card shows the email before it's sent. A typical general goal takes under a minute after confirming; a shopping goal takes 15–25 minutes. When the goal asks for a PDF or a report, the plan ends with a PDF step, and the answer comes with a report card to open or download it.

**PDF reports**: every finished reply has a "Save as PDF" link. The reply's Markdown becomes an A4 report (title, date, headings, lists and tables, citations linked to a numbered Sources list, page numbers), printed by the Chromium Playwright already installs, with JavaScript off and every network request refused. Each reply's PDF is printed once and kept in `data/reports/` (a cache: it's printed again if missing).

**The Code agent's sandbox** (`backend/app/assistant/workspace.py`, `infra/sandbox/`): each command runs in a fresh Docker container with Python 3, Node 22, gcc/g++, Java and Go, and no network, so nothing can be installed or downloaded. The container has no capabilities, a read-only root, 512 MB of memory, one CPU, 128 processes, 64 MB each for `/workspace` and `/tmp`, and 60 seconds. The workspace goes in and comes out as a tar stream rather than a mounted folder, and only regular files within the size limits come back, so a command can't plant a link to a host file or fill the disk. Workspaces are folders under `data/workspaces/<chat id>/`, deleted with their chat. The preview runs in CodeSandbox's in-browser bundler, which receives the workspace's files.

**The research pipeline** (`/research`, the deep mode to be):

The pipeline every run goes through, independent of use case:

goal (browser) → API → Postgres → worker → LLM plan → **operator confirms the plan** → worker runs the steps with their tools, pausing **for operator approval** before any tool that needs it → COMPLETED.

Local and free only: Postgres, SearXNG for web search, and an LLM through Ollama (any LangChain `provider:model` works).

**Use case: an AI shopping research team.** "I need a laptop for programming + gaming under ₹1 lakh", "a mixer grinder for a family of 4 under ₹5000". A team of agents works out what matters for that kind of product from buying guides on the web, shortlists products from Indian stores, checks their prices, specs and reviews, critiques them, and recommends one: "X is the best choice because…", with runners-up and the problems found. Nothing about a category is hardcoded: criteria, specs and reviews are all fetched from the web, and every fact the agents use cites its source URL. The only fixed check is your budget.

| Agent | Runs | Fetches | The LLM | Produces |
|---|---|---|---|---|
| Requirement | while planning | buying guides via web search | reads the request, turns the guides into criteria | category, budget, uses, must-haves, criteria with source links, shown with the plan |
| `agent.research` | step | store searches | — | up to 5 products within budget, best rated first |
| `agent.price` | step | each product searched in every store | judges which listings are the same model and configuration | each product's cheapest offer |
| `agent.specs` | step | product page + a web search per product | finds each criterion's value in what was fetched | value + source per criterion, or "unknown" |
| `agent.review` | step | product page reviews + review articles | lists pros and cons | store rating, pros and cons with sources |
| `agent.critic` | step | — | checks each product against the criteria, reviews and missing facts; code checks the budget | issues with severity |
| `agent.decision` | step | — | picks one, from the shortlist only | the pick and why, runners-up, caveats |
| `notify.email` | last step, after your approval | — | — | emails you the recommendation |

A run takes 15–25 minutes on a local 9b model: the agents read about 30 pages and make about 25 LLM calls.

## Project workspaces and research tools

- **Projects** in the chat sidebar group conversations under one account. Project chats share instructions, uploaded PDFs, workspace files, and recent research context. Personal chats keep their own files.
- **Tables for the Data agent**: attach a UTF-8 CSV or an XLSX file (its first worksheet) with the paperclip, the same button as PDFs. Each table shows as a chip above the message box; opening it shows the **spreadsheet analyst**, which can also import a named worksheet. Preview the rows, ask a question, or choose count, median, mean, sum, minimum, or maximum with an optional grouping column. Download the complete grouped CSV or a PNG of the leading groups. The **Data** chat agent can answer questions about the same tables. Imports support up to 2 MB, 10,000 data rows, 100 columns, and 200,000 characters of normalized CSV per worksheet. Numeric calculations skip nonnumeric cells and report their count.
- **Request changes** on an unconfirmed Deep plan submits instructions for replanning. Inspect the new steps before confirming. Execution and email approval use the existing worker and approval controls.
- **Edit as document** on an assistant reply opens a versioned copy. Select a section or passage, propose a rewrite or edit manually, inspect the difference, and accept or reject it. Accepted text can be exported as Markdown or PDF.
- **Price watches and alerts** on the research page schedules checks of a saved retailer listing. The worker records observations and in-app threshold alerts. A missing listing is recorded as unavailable. The worker must be running for scheduled checks.
- **Compare saved runs** on the research page compares product evidence from two or three runs. Price changes require matching product identity and dated observations. Differences and missing evidence remain visible.

Existing installations need the updated Python dependencies, the web build, and Alembic migrations through `0021`. Restart the API and worker after upgrading.

## Layout

The React source is grouped under `web/src/features/` by feature, with shared UI in `components/`, API calls in `lib/`, and global CSS in `styles/`. Run the dashboard tests with `npm --prefix research test`.

| Folder | Holds |
|---|---|
| `backend/` | The Python project: `app/`, `prompts/` (the LLM prompts), `migrations/` (Alembic), `tests/`, `alembic.ini` and `pyproject.toml`. Python commands run from here. |
| `backend/app/assistant/` | The assistant: one file per agent (`chat_agent.py`, `search_agent.py`, `code_agent.py`, `document_agent.py`, `deep_agent.py`), the agents as Deep mode steps (`skills.py`), the router (`registry.py`), the code agent's sandbox (`workspace.py`), the docs agent's PDF index (`documents.py`), PDF reports (`reports.py`) and the HTTP routes (`chats.py`, `files.py`). Its `__init__.py` describes how a message flows. |
| `backend/app/llm.py` | Calling the model chain (`LLM_MODEL` then `LLM_FALLBACKS`); used by the assistant and the research pipeline. |
| `backend/app/` (the rest) | The API (`main.py`, `auth.py`), the database (`db.py`) and the planner engine Deep mode and the research page share: planner (`graph.py`), shopping agents (`agents.py`), tools (`tooling.py` defines a tool, `tools.py` lists them) and worker (`worker.py`). |
| `web/` | The React app (Vite, TypeScript) for the assistant: `ChatScreen.tsx` (state and layout), `Transcript.tsx` (messages), `Composer.tsx` (the message box), `FilesPanel.tsx` and `Preview.tsx` (the code agent's files), `Attachments.tsx` (attached PDFs), `RunCard.tsx` (a Deep mode plan), `Landing.tsx` and `WaveBars.tsx` (the landing page), `api.ts` (the backend calls). `npm run build` writes `web/dist/`, which the API serves at `/`. |
| `research/` | `index.html`, the research pipeline's page. The API serves it at `/research`. |
| `infra/` | Config for the compose services (`searxng/settings.yml`) and the code agent's sandbox image (`sandbox/Dockerfile`). |
| root | `compose.yaml` (Postgres, Mailpit, SearXNG), `.env` / `.env.example`, this README. |

## How it works

- **Tools** (the agents) are defined once, in `backend/app/tools.py`: name, description, argument and result models, the function that runs, `requires_approval`, and `input_from` (the tools whose results it reads; the worker passes it the results of every completed step upstream of it). The LLM agents live in `backend/app/agents.py`, with their prompts in `backend/prompts/`. The worker copies the tools into the `tool_registry` table at startup; that table's `active` column switches a tool on or off without a deploy.
- **Stores** (`backend/app/stores.py`): each store's own search page. Plain HTTP first; headless Chromium (Playwright) for stores that render results with JavaScript (Vijay Sales) or when HTTP is blocked. A store that fails is listed in `failed` and doesn't stop the others. Croma blocks headless Chromium too, so it's left out.
- **The web** (`backend/app/web.py`): search goes through a local SearXNG (`compose.yaml`), which spreads queries over several engines; scraping one engine directly gets blocked within a few queries. Pages are read as visible text, cut to the parts around what the agent is looking for. Only public addresses are fetched, redirects and the browser's requests included, since URLs come from search results.
- **Planning** (`backend/app/graph.py`): the requirement agent runs first, then the worker sends `backend/prompts/planner_pre.md` (with the active tools) + the goal + `backend/prompts/planner_post.md` to `LLM_MODEL` via LangChain structured output, then validates the plan: known tools, arguments match, `depends_on` only names earlier steps, a tool with `input_from` depends on a step of that tool, and an approval tool only as the final step. An unsupported goal comes back as an empty plan whose summary says why.
- **The flow is one LangGraph** with Postgres checkpoints: `planner` → `plan_review` (pause) → `dispatch`, one step at a time. The run pauses at PLAN_READY for you to confirm, and at AWAITING_APPROVAL before a tool that needs approval. Your decision changes `runs.status`; the worker then resumes the graph.
- **Tool calls** get the step id as an idempotency key, so a retry after a crash or a lost reply never repeats a side effect. A failing call is retried up to 3 times, then the run is EXECUTION_FAILED.
- **Leases**: a worker leases a run before driving it and renews the lease while it works, so a step that takes minutes keeps it. If a worker dies, another picks the run up from its last checkpoint once the lease runs out.

## Setup

The production Compose overlay uses a host-side sandbox service on Linux. On the Vultr deployment, the checkout is at `/opt/orchestrator`. From that directory, build the sandbox image with `docker build -t orchestrator-sandbox infra/sandbox`, install `infra/sandbox/orchestrator-sandbox.service` in `/etc/systemd/system/`, then run `systemctl daemon-reload` and `systemctl enable --now orchestrator-sandbox.service`. Restart the service after updating the broker or workspace runner. The API and worker connect through a local Unix socket. The broker runs the same network-disabled sandbox with fixed Docker arguments.

Needs Python 3.12+, Node 20+, an LLM (a free [Groq](https://console.groq.com) key, or [Ollama](https://ollama.com) locally), and Postgres 16+ on `127.0.0.1:5433`. The easiest way to get that Postgres is Docker: `docker compose up -d postgres`. A locally installed Postgres works too; point `DATABASE_URL` at it.

**macOS / Linux**

```bash
cp .env.example .env            # app, alembic and the worker all read it
docker compose up -d postgres mailpit searxng
uv venv && uv pip install --python .venv/bin/python -e 'backend[test]'
source .venv/bin/activate
playwright install chromium     # headless browser for stores that need one (~100 MB)
cd backend && alembic upgrade head
ollama pull qwen3.5:9b          # or set LLM_MODEL in .env and pull that model
cd ../web && npm install && npm run build   # the assistant workspace
cd .. && docker build -t orchestrator-sandbox infra/sandbox   # the Code agent's sandbox (~2 GB, once)
```

**Windows (PowerShell)**

```powershell
copy .env.example .env
docker compose up -d postgres mailpit searxng   # or use a local Postgres on port 5433
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e 'backend[test]'
.\.venv\Scripts\python.exe -m playwright install chromium
cd backend; ..\.venv\Scripts\python.exe -m alembic upgrade head
ollama pull qwen3.5:9b
cd ..\web; npm install; npm run build
cd ..; docker build -t orchestrator-sandbox infra/sandbox
```

## Run

Three terminals, the last two in `backend/` (on Windows use `..\.venv\Scripts\python.exe -m ...`):

```bash
ollama serve                         # skip if the Ollama app is already running
uvicorn app.main:app --reload        # API + page on http://127.0.0.1:8000
python -m app.worker                 # plans runs and runs their steps
```

Open http://127.0.0.1:8000, create an account and start chatting. To work on the web app, run `npm run dev` in `web/` as well and open http://localhost:5173: it reloads on every change and passes `/api` to the API. Google sign-in appears once `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` are set (see `.env.example`).

For the research pipeline open http://127.0.0.1:8000/research and try: "I need a laptop for programming + gaming under ₹1 lakh." After a couple of minutes the page shows what the requirement agent understood, the criteria it fetched (each with its source), and the plan (research → price, specs, review → critic → decision → email), with Confirm / Reject. After you confirm, the agents run (15–25 minutes) and the page shows the recommendation and asks you to approve the email. Approve, then open Mailpit at http://127.0.0.1:8025 to read it. To send real email instead, set the `SMTP_*` and `NOTIFY_EMAIL` values in `.env` (see `.env.example`). `/health` returns 503 until both Postgres and the Ollama model are available.

## API

| Endpoint | Does |
|---|---|
| `POST /api/v1/runs` `{"goal": "..."}` | Creates a run (goal: 10–2000 chars) → 201, status `CREATED` |
| `GET /api/v1/runs/{id}` | Current state and `state_version` of a run |
| `GET /api/v1/runs/{id}/events?after_sequence=N` | The run's audit events after sequence N |
| `GET /api/v1/runs/{id}/metrics` | Observed worker, model, search, fetching, cache and completed approval-wait measurements; unavailable legacy measurements stay null |
| `GET /api/v1/runs/{id}/plan` | The current plan version with its steps, statuses and results |
| `POST /api/v1/runs/{id}/decision` `{"decision", "expected_version"}` | `confirm`/`reject` at PLAN_READY, `approve`/`reject` at AWAITING_APPROVAL |
| `GET /health` | Checks the database and the Ollama model |
| `POST /api/v1/auth/signup` `{"email", "password", "name"?}` | Creates an account (password: 12+ characters) and signs it in → 201 |
| `POST /api/v1/auth/login` / `POST /api/v1/auth/logout` / `GET /api/v1/auth/me` | Session cookie sign-in, sign-out and the signed-in account |
| `GET /api/v1/auth/google/start` → `/google/callback` | Google sign-in (authorization code + PKCE); `GET /api/v1/auth/config` says whether it's enabled |
| `GET`/`POST /api/v1/chats`, `GET`/`PATCH`/`DELETE /api/v1/chats/{id}` | The signed-in account's chats; `GET` one returns its messages |
| `POST /api/v1/chats/{id}/messages` `{"content", "agent": "auto"}` | Sends a message; the reply streams back as Server-Sent Events: `start`, then `status` (what the agent is doing), `sources` (what it will cite) and `token`…, then `done` or `error` with the saved reply |
| `GET /api/v1/agents` | The agents a message can be sent to |
| `GET /api/v1/chats/{id}/files` | The chat's workspace files `[{path, size}]` |
| `GET /api/v1/chats/{id}/files/{path}` | One file's text (`content: null` for a binary file) |
| `GET /api/v1/chats/{id}/workspace.zip` | The workspace as a zip |
| `GET /api/v1/chats/{id}/documents` | The chat's attached PDFs `[{id, filename, pages, size}]` |
| `POST /api/v1/chats/{id}/documents` (multipart `file`) | Attaches a PDF; it is read and indexed before this returns → 201 (413 too large, 422 not usable) |
| `GET /api/v1/chats/{id}/documents/{doc}/file` | The PDF itself, shown in the browser (citations add `#page=N`) |
| `DELETE /api/v1/chats/{id}/documents/{doc}` | Removes a PDF and its passages |
| `GET /api/v1/chats/{id}/messages/{message}/pdf` (`?download=true` to save) | A finished reply as a PDF report |

A decision must carry the run's current `state_version`. A stale version, or a decision that doesn't match the pause, returns 409. Errors always look like `{"error": {"code", "message", "request_id", "details"}}`, and every response has an `X-Request-ID` header.

## Data model

- `runs`: the current state of each run. `status` only changes through `app.runs.transition()`, which checks the move against `TRANSITIONS` in `backend/app/schemas.py` and the caller's `expected_version`, then bumps `state_version` and writes an audit event in the same transaction. `plan_version` points at the current plan; `lease_owner` / `lease_until` show which worker holds the run.
- `audit_events`: the append-only history, including every decision (`PLAN_CONFIRMED`, `STEP_APPROVED`, ...) and the full plan JSON in `PLAN_SAVED`. A database trigger refuses UPDATE, DELETE and TRUNCATE.
- `plans`: one row per (run, version), with the summary, the model that wrote it, and the requirements and criteria. `steps`: each plan's steps (`step_key`, `depends_on`, tool, arguments) and their execution state (status, result, error, attempts).
- `tool_registry`: the tools from `backend/app/tools.py`, plus the `active` switch.
- `notifications`: one email record per step. `attempted_at` reserves delivery before SMTP sends; `sent_at` records acceptance. A timeout or worker crash after reservation leaves delivery uncertain and fails the step without resending. Check the recipient inbox and SMTP logs before manually sending again. Connection/authentication failures before reservation can retry. This trades automatic recovery for avoiding duplicate delivery; SMTP cannot guarantee exactly-once delivery.
- LangGraph's checkpoint tables record where each run's graph paused; the worker creates them at startup.

Schema changes go through a new Alembic migration in `backend/migrations/versions/`. To browse the data (TablePlus, psql, ...): host `127.0.0.1`, port **5433**, user `orchestrator`, password `local-dev-only`, database `orchestrator`.

Explicit numeric INR budgets override model output: `INR 1` stays ₹1, and `35k`, `₹1 lakh`, `Rs. 1,00,000` and `3 thousand rupees` are supported. Conflicting amounts or unsupported worded budgets fail planning and ask for a numeric budget. Without a stated amount, the model cannot invent a spending limit. An explicit “do not email” or “without email” request ends the plan at the recommendation and also blocks email from older saved plans.

Web evidence must match the category or product in its search title/snippet before the agents fetch or cite it. Searches use strict safe search. The relevance check may discard useful sources whose snippets omit the product; when evidence is missing, the agents report unknowns rather than use unrelated results. It is not a content safety classifier.

## Test

Needs Postgres running. Tests drop and rebuild their own `orchestrator_test` database from the migrations; the dev database is never touched. The LLM, the web, the stores and SMTP are faked, so neither Ollama, SearXNG nor the network is needed: the stores answer with real search pages saved in `backend/tests/fixtures/`. When a store changes its markup and its parser breaks, save a fresh page there and fix the parser in `backend/app/stores.py`.

```bash
cd backend && pytest
cd web && npm test
```

## Evidence and evaluations (Part 1)

New research results include application-owned product IDs, source excerpts and UTC retrieval timestamps. Retailer offers keep their own prices and observation times; offers accepted by the price agent share the candidate's identity. Identity normalization preserves configuration tokens. It deliberately does not merge ambiguous series names or infer missing capacities.

Specifications with the same conservative identity share evidence. New plans run price before specs/reviews, passing confirmed same-product aliases to both. A URL alone cannot merge configurations: the matched listing title must agree too. Different source values remain visible as a conflict and the comparison value becomes `unknown`. Reviews need a quote found in the supplied source text. Search snippets are labeled separately from fetched pages. The final recommendation rechecks named-model constraints and only describes specifications backed by saved evidence. Legacy results remain readable, but missing provenance is marked for review rather than assigned invented timestamps. All metadata is saved in the existing JSONB results; no migration is required.

Expand **Source evidence** on the recommendation or a runner-up to inspect claims, quotes, source links and retrieval times. The automated consistency status checks traceability and constraints, not whether a source is trustworthy or a paraphrase is factually correct. Conflicting values, missing evidence and unknown offer times remain explicit concerns.

The evaluation pack has 18 labeled goals. With the API and worker running, from `backend/`:

```powershell
..\.venv-qa\Scripts\python.exe -m app.evaluate --case headphone-named --output eval-results
..\.venv-qa\Scripts\python.exe -m app.evaluate --output eval-results
..\.venv-qa\Scripts\python.exe -m app.evaluate --manual eval-results/manual_claims.csv
```

Use your configured Python environment if it has a different name. Reusing the output folder resumes saved run IDs. The default timeout is 30 minutes per case. Every bundled goal forbids email, and the runner never approves email or other side-effect pauses. JSON and Markdown summaries distinguish completed workflows, recommendations, constraint failures, expected abstentions and infrastructure failures. A CSV provides source claims for manual review; citation accuracy stays unmeasured until a reviewer supplies judgments. See [the evaluation guide](backend/evals/README.md) for metric definitions and limitations.

Tests fake the LLM, search and retailers. Passing them does not establish live recommendation accuracy. Run the live evaluation pack and inspect its manual sample before reporting new quality or latency numbers.

## Research performance and follow-up (Part 2)

The worker now measures planning, each tool attempt, model calls (including schema repairs), model-slot waiting, search, retailer retrieval and page fetching. One `WORKER_METRICS` audit event stores a snapshot for each completed or failed owned worker invocation. Metrics writes do not change run status or approval versions. `/api/v1/runs/{id}/metrics` combines those snapshots and completed user approval waits. `worker_pickup_seconds` measures the observed delay from the run's last database update to a successful claim; crash recovery may include lease-expiry delay. Operation durations can overlap or nest, so adding them is not elapsed wall time.

During an invocation, a 64-entry LRU cache reuses retailer searches for 60 seconds, SearXNG results for 120 seconds and page text for 300 seconds. Page text retained in the cache is bounded to 200,000 characters per page; each agent still receives its own focused excerpt. Cached findings keep their original observation/retrieval timestamp. Empty results and errors are not cached. Duplicate concurrent loads coalesce, and mutable values are copied before reuse. The cache ends with the invocation, so it is not a durable cross-worker or cross-user store. Saved Part 1 evidence remains available after restart.

Independent retailer searches use at most three threads and return results in configured store order. A failing store still leaves the other results intact. Browser rendering is limited to one concurrent browser per process, and model invocations use a process-wide lock. Multiple worker processes can still compete for the same local model server; this change does not add model-serving capacity. A fresh price observation of the exact same listing replaces its older value, including price increases.

After initial specification extraction, the team can investigate missing or conflicting properties. Explicit shopper requirements take priority. The worker shares a budget of at most two additional search calls and two model invocations (including repairs), starting a 60-second scheduling window when follow-up begins. It searches for official specifications, checks relevance before reading one result page per query, validates quotes using the existing evidence checks, and retains conflicting observations. Search wording alone does not establish a source as authoritative. The result records resolved, unknown, conflicting, failed or budget-exhausted outcomes.

The follow-up deadline stops scheduling additional operations; an already-running network request retains its existing timeout. Extra model requests use the remaining follow-up time as their request timeout. The deadline is not a hard kill of an in-flight request. No source still means `unknown`. Extra research requires a worker invocation scope, so standalone extraction calls do not silently launch it.

Save evaluations to a new output directory for each comparison:

```powershell
python -m app.evaluate --output eval-results/part-two
python -m app.evaluate --report-only --output eval-results/part-two --baseline eval-results/baseline
```

Run these from `backend/` in the installed Python environment. Baseline comparisons require matching goals and expected labels; they separate terminal run time, worker time, user waits, cache counts, constraint adherence and mechanical evidence coverage. Missing old measurements remain null. The evaluator briefly drains final worker metrics after terminal state changes; incomplete snapshots do not produce worker speedup claims. This implementation has fixture-based verification, not a measured live-model speedup. Human citation accuracy remains a separate evaluation.

## Conversation, revisions and local preferences (Part 3)

Run `alembic upgrade head` from `backend/` before using these features. Migration `0010` adds persisted conversation turns, requirement revisions and the local preference profile.

Open a run and use **Discuss this recommendation** to ask about its trade-offs or saved sources. Answers use completed research already stored for that run, with source excerpts and retrieval dates. Missing evidence remains unknown; a follow-up answer does not establish today's price. Conversation survives reloads. If sending loses its reply, **Retry last question** reuses the request ID to avoid creating a duplicate question. A failed saved answer can be followed by a new message after fixing the reported problem.

Describe a change in chat or expand **Edit requirements** to propose a budget, priority or excluded-brand change. Review the proposed requirements and explicitly confirm or reject the revision. Confirmation creates a linked child run and opens it; review and confirm its plan before research proceeds. The original run, recommendation and revision history remain accessible through **Open the previous run and its results**. Check **Refresh prices**, or explicitly ask for a price refresh in chat, when you need new price observations rather than historical saved prices.

**Saved preferences** edits one optional local profile in local mode, or the signed-in account’s own profile in account mode (Part 4). Set a budget, preferred/excluded brands and priorities, then explicitly save. Clear removes the saved values. New requests use them when **Use saved preferences** is checked; explicit requirements in the current request take precedence. Chat and revision changes do not automatically update this profile. A version conflict reloads the latest preferences for you to review before saving again.

Additional API routes are `GET`/`POST /api/v1/runs/{id}/messages`, `GET`/`POST /api/v1/runs/{id}/revisions`, `POST /api/v1/runs/{id}/revisions/{revision_id}/decision`, and `GET`/`PUT`/`DELETE /api/v1/preferences`. Mutations use the current run or profile version. Message requests additionally require a stable `client_message_id`; retry the same content with that ID after an uncertain response.

## Comparisons, run controls, accounts and deployment (Part 4)

Run `alembic upgrade head` from `backend/` before starting the API and worker. Migrations `0011` and `0012` add account sessions and worker heartbeats. Select up to three products in the comparison panel to inspect saved prices, specifications, caveats and source evidence. Unknown and conflicting values stay visible. The comparison uses saved observations; request a price refresh for new prices.

Open a previous run from searchable history. Progress uses resumable server events, with polling when the event stream is unavailable. **Cancel run** records `ABORTED` and prevents later steps from starting. An external request already in progress may finish; cancellation does not recall an email whose delivery has started. The worker checks cancellation again before reserving SMTP delivery.

Before approving email, review its recipient, subject and full body. `GET /api/v1/runs/{id}/email-preview` returns those fields, the email step ID and a SHA-256 `digest`. Send that value as `preview_digest` alongside `decision: "approve"` and the current `expected_version`. Approval saves this exact content. The sender checks it again before delivery; a changed recipient, subject, recommendation or rendered requirements needs fresh approval. SMTP retry and uncertain-delivery handling remain as described above. Account mode requires the preview digest. For existing local clients, omitting it binds approval to the current preview; direct legacy local tool calls without a saved approval remain supported.

Local operation defaults to `AUTH_MODE=local`. To enable separate accounts, set `AUTH_MODE=accounts` in `.env`, run the migrations, and create each account from `backend/`:

```powershell
..\.venv-qa\Scripts\python.exe -m app.auth
```

Use your installed Python environment if its name differs. The command prompts for a username and a password of at least 12 characters. It stores a salted password hash. Sign in through the page; sessions expire after 24 hours by default, and signing out revokes the session. Account mode restricts runs, evidence, chat, revisions, history and preference profiles to their owner. Existing local runs keep their `local` owner and do not transfer to a new account. Mutating API requests in account mode require the session cookie and a matching `Origin` header.

Default account limits are 20 new runs per day, 100 follow-up questions per day, 40 questions per run and 30 sign-in attempts per source IP in 15 minutes. The corresponding `AUTH_*` settings appear in `.env.example`. Use `AUTH_COOKIE_SECURE=true` when serving through HTTPS. The bundled Compose ports bind to loopback for local use; choose your own database credentials and HTTPS proxy before exposing a shared installation.

The application container includes Python, Chromium and its Linux dependencies. The Compose overlay adds separate migration, API and worker services to the existing database, SearXNG and Mailpit services. From the repository root, with Docker running and `.env` present:

```powershell
docker compose -f compose.yaml -f compose.app.yaml config --quiet
docker compose -f compose.yaml -f compose.app.yaml up -d --build
docker compose -f compose.yaml -f compose.app.yaml exec api python -m app.auth
docker compose -f compose.yaml -f compose.app.yaml ps
```

The Code agent's commands need Docker where the API runs, so in the containers it can write and edit files but not run them (it says the sandbox isn't available). Giving the API container the Docker socket would hand it control of the host, so the overlay doesn't. The Code agent's workspaces and the attached PDFs live in the `workspaces` and `documents` volumes, so they survive rebuilds; the Docs agent's embedding model is downloaded into the image when it's built. The overlay defaults to account mode. Set `AUTH_MODE=local` explicitly for the original single-operator workflow. Open [the application](http://127.0.0.1:8000) and [Mailpit](http://127.0.0.1:8025). Ollama runs on the host at `http://host.docker.internal:11434`; it must listen on an address reachable from containers and have `LLM_MODEL` available. Set `OLLAMA_HOST_DOCKER` to use another address. The overlay points SMTP at Mailpit; set `SMTP_HOST_DOCKER`, `SMTP_PORT` and the existing SMTP credential settings to use another server. It keeps `.env` out of the image.

`GET /health` checks the database and configured model. `GET /ready` also requires a recent worker heartbeat and a working SearXNG JSON search response; it returns 503 when a dependency is unavailable. API container health uses `/ready`. Worker container health runs `python -m app.readiness --worker`, which checks the persisted heartbeat. Migrations must finish before either application service starts.

For a container update, build the new image, back up Postgres, then run the same Compose startup command. The migration service applies pending migrations before API and worker startup. Do not use `down -v` when preserving stored research. The overlay configures local containers; it does not publish a site or provision an external host.

Production adds `compose.prod.yaml` (Caddy serving HTTPS for `DOMAIN`; see `.env.example`) and runs a release tag, never a moving `main`. Tag a green commit on `main` with `git tag vX.Y.Z && git push origin vX.Y.Z`, then on the server run `git fetch --tags && git checkout vX.Y.Z && docker compose -f compose.yaml -f compose.app.yaml -f compose.prod.yaml up -d --build`. To roll back, run the same command with the previous tag (migrations only move forward, so back up Postgres before a release that adds one).

Additional routes are `GET /api/v1/runs?q=...&limit=50&offset=0`, `POST /api/v1/runs/{id}/cancel` with `expected_version`, and `GET /api/v1/runs/{id}/stream?after_sequence=N`. Event clients can resume using `Last-Event-ID`. Authentication uses `GET /api/v1/auth/me`, `POST /api/v1/auth/login` and `POST /api/v1/auth/logout`.
