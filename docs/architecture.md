# Architecture

This page follows one message from the moment the user presses Send until the answer is saved. It names the file and function that handles each step.

## The pieces

```mermaid
flowchart LR
    subgraph Browser
        UI["React app<br/>web/src"]
    end
    subgraph API["FastAPI (backend/app)"]
        MW["AuthMiddleware<br/>auth.py"]
        CH["send_message<br/>assistant/chats.py"]
        RT["route<br/>assistant/registry.py"]
        AG["Agents<br/>chat · search · code · docs · data · deep"]
        LLM["Model chain<br/>llm.py"]
    end
    subgraph Services
        PG[("Postgres 16<br/>+ pgvector")]
        SX["SearXNG<br/>web search"]
        SB["Docker sandbox<br/>code runs"]
        WK["Worker<br/>worker.py"]
    end
    GQ["Groq gpt-oss-120b → 20b<br/>→ local Ollama Qwen"]

    UI -- "POST /api/v1/chats/{id}/messages" --> MW --> CH --> RT --> AG
    AG --> LLM --> GQ
    AG -- search --> SX
    AG -- docs: vector search --> PG
    AG -- code --> SB
    AG -- deep: creates a run --> PG
    WK -- claims and runs it --> PG
    CH -- "Server-Sent Events" --> UI
    CH -- saves messages --> PG
```

| Part | What it is | Where |
|---|---|---|
| Frontend | React 19 + Vite + TypeScript, React Router for `/`, `/login`, `/signup` and `/chat/:chatId` | `web/src` |
| API | FastAPI. In development, Vite proxies `/api` to it on port 8000. In production, it serves the built app too | `backend/app/main.py` |
| Auth | Our own email/password and Google sign-in, with a session cookie | `backend/app/auth.py` |
| Agents | One module per agent, all listed in one registry | `backend/app/assistant/` |
| Models | Groq `gpt-oss-120b`, falling back to `gpt-oss-20b`, then a local Ollama Qwen | `backend/app/llm.py` |
| Prompts | One Markdown file per prompt (`router.md`, `search.md`, `documents.md`…) | `backend/prompts/` |
| Database | Postgres 16 with pgvector: users, chats, messages, documents and their vectors, deep-mode runs | `backend/app/db.py`, Alembic migrations |
| Web search | SearXNG, a self-hosted search engine, in Docker | `compose.yaml` |
| Code sandbox | A Docker container with time, memory and output limits for running the Code agent's programs | `assistant/workspace.py` |
| Worker | A separate process that runs Deep mode plans in the background | `backend/app/worker.py` |

## One message, end to end

```mermaid
sequenceDiagram
    participant U as Browser (ChatScreen.tsx)
    participant M as AuthMiddleware
    participant C as chats.send_message
    participant R as registry.route
    participant A as agent.reply
    participant L as llm.py → Groq
    participant D as Postgres

    U->>M: POST /api/v1/chats/{id}/messages {content, agent:"auto"}
    M->>M: session cookie → user, same-origin check
    M->>C: request (owner known)
    C->>D: check chat is yours, message limit, load history, save user message
    C->>R: route(content, "auto", history, previous agent)
    R->>L: pick one agent id (structured output)
    L-->>R: "search"
    C-->>U: event: start {agent:"search"}
    C->>A: search_agent.reply(history, content)
    A-->>U: event: status "Searching the web for…"
    A-->>U: event: sources [{title,url}…]
    A->>L: stream answer
    L-->>U: event: token … token … token
    C->>D: save assistant message (text, agent, model, sources)
    C-->>U: event: done {message}
```

### 1. The browser sends the message

`send()` in `web/src/features/chat/ChatScreen.tsx` creates the chat if there isn't one yet (`ensureChat()`, which also changes the address to `/chat/<id>`). It then calls `sendMessage()` in `web/src/lib/api.ts`. That function POSTs `{ content, agent }` and reads the response as a stream. `agent` is `"auto"` unless the user picked an agent chip in the composer.

The stream is Server-Sent Events: lines of `event: <name>` and `data: <json>`. `parseEvents()` splits them, and `send()` updates the screen for each one:

| Event | What the screen does |
|---|---|
| `start` | Shows the user's saved message and which agent is answering (its ghost icon) |
| `status` | Shows what the agent is doing ("Reading 3 of 6 results") |
| `sources` | Shows the citation list, so `[1]` in the answer becomes a link |
| `activity` | Code agent only: one tool call (file written, command run). Refreshes the files panel |
| `token` | Appends text, so the answer types out live |
| `done` / `error` | Replaces the live text with the saved message, plus an error note if it failed |

The Stop button aborts the fetch. The server still saves whatever text had arrived.

### 2. Authentication

Every `/api/v1` request first passes through `AuthMiddleware` (`auth.py`):

- The `orchestrator_session` cookie (HttpOnly, SameSite=Strict) holds a random token. The database stores only its SHA-256 hash, and `session_identity()` looks it up to find the user.
- If there's no valid session, the request gets a 401, except for the sign-in routes.
- A request that changes something (POST, PATCH, DELETE) must come from our own origin (`_same_origin()`), otherwise it gets a 403. This blocks cross-site request forgery.
- The user's id is stored for the rest of the request. Every query after this filters by `current_owner()`, so one user can never read another's chats.

### 3. The chat endpoint

`send_message()` in `assistant/chats.py`:

1. Rejects an unknown agent name.
2. `owned(db, chat_id, lock=True)` checks that the chat belongs to this user. The row lock keeps two messages sent at the same moment from interleaving.
3. `enforce_message_limit()` applies the per-user quota.
4. `history()` loads the recent turns that fit in about 12,000 characters. The cap keeps prompts inside Groq's free-tier token limits.
5. It looks up which agent wrote the last reply, so follow-ups stay with it.
6. It saves the user's message and, on the first message, uses it as the chat's title.

### 4. Routing: which agent answers

`route()` in `assistant/registry.py` decides in this order:

1. **The user picked an agent:** use it.
2. **Ask each agent for its context in this chat.** Docs answers with the attached PDFs ("manual.pdf (40 pages), which begins …") or `None` when there are none. Data does the same with uploaded tables. `None` removes that agent from the choices.
3. **Only one agent is possible:** use it without a model call.
4. **Otherwise, ask the model.** It gets `prompts/router.md`, every agent's description and context, the last two turns, and which agent wrote the last reply. The reply must match a schema built on the spot, `agent: Literal["chat", "search", …]`, so the model can only return a real agent id.
5. **If the model call fails, use Chat.** A routing failure never fails the message.

Deep is marked `routable=False`, so only the user can choose it: Deep starts a background run that needs their confirmation.

### 5. The agent runs

`send_message` calls `registry.AGENTS[agent].reply(history, content, chat_id)`. Every agent has the same shape (`assistant/base.py`): a generator that yields

- `Event("status" | "sources" | "activity" | "run", data)` for everything that isn't answer text, and
- `(model_name, text)` pairs for pieces of the answer.

`send_message` turns each one into an SSE event as soon as it arrives. If an agent raises `ReplyError`, its message is written for the user and is shown as is.

What each agent does inside `reply()`:

| Agent | File | Steps |
|---|---|---|
| **Chat** | `chat_agent.py` | System prompt, history and message → streams the model's answer |
| **Search** | `search_agent.py` | Model writes 1–2 search queries → SearXNG (in parallel) → removes duplicates, keeps 6 sources → reads the top 3 pages for up to 8 s, keeping the text around the query words → `sources` event → streams an answer that cites `[1]…[6]`. Every page fetch is checked so it can't reach a private address (SSRF protection) |
| **Docs** | `document_agent.py` + `documents.py` | Embeds the question with a local model → pgvector returns the 6 closest passages (cosine distance). A short follow-up is also searched together with the previous question → `sources` event with page links → streams an answer citing pages |
| **Code** | `code_agent.py` + `workspace.py` | A loop of up to 12 rounds. The model calls tools (list, read, write, edit or delete files, run a command), and each call runs in the chat's workspace and the Docker sandbox and is reported as `status` and `activity` events. The loop ends when the model answers without calling a tool |
| **Data** | `datasets.py` | Picks the uploaded table → model turns the question into one calculation (count, sum, mean… optionally grouped) → Python computes it → returns a Markdown table |
| **Deep** | `deep_agent.py` | Creates a run in Postgres and yields a `run` event. The reply is saved as a "running" message that shows the plan. See below |

### 6. Calling the model

Every agent calls the model through `llm.py`:

- **`ask_llm(schema, system, human)`** makes one structured call that returns a Pydantic object. The router, search queries and Data's calculation use it. If the reply doesn't fit the schema, it is shown back to the model with the error, once.
- **`stream_chain(messages)`** streams a plain-text answer.
- **`stream_chunks(messages, tools)`** streams one turn that may call tools (used by the Code agent).

All three try the models in order (`LLM_MODEL`, then `LLM_FALLBACKS`): Groq `gpt-oss-120b` → `gpt-oss-20b` → local Ollama Qwen. A rate limit or outage on one model hands over to the next. Once text has reached the user, a stream can't switch models, so a failure mid-answer is saved as a partial reply.

### 7. Saving the reply

The `finally` block in `send_message` always runs, even when the user pressed Stop or the model failed halfway. It saves the assistant message with its text, agent, model, sources, tool activity and status:

| Status | Meaning |
|---|---|
| `complete` | Finished normally |
| `partial` | Some text arrived, then it stopped |
| `failed` | Nothing arrived |
| `running` | A Deep run is still going |

The last event is `done` (or `error`) with the saved message. Reopening the chat later (`GET /api/v1/chats/{id}`) shows exactly what was saved.

## Before the question: attaching files

Files are processed when they're attached, not when a question is asked, so questions stay fast.

**PDF → Docs agent.** The paperclip calls `POST /api/v1/chats/{id}/documents` (`files.py`), which calls `documents.add()`:

1. **Size check, then a SHA-256 hash of the bytes.** A PDF the chat already has comes back without being read again.
2. **Text extraction in a separate process** with time and memory limits (`pdf_text.py`), so a malicious PDF can't freeze the server.
3. **Split into passages** of about 180 words that overlap by 30 words and never cross a page, so every passage has one page to cite.
4. **Embed every passage** with `BAAI/bge-small-en-v1.5`, run locally through fastembed: 384 numbers per passage, no API cost.
5. **Store everything.** A `Document` row, one `DocumentChunk` row per passage with its vector, and the PDF file on disk, so a citation can open it at the right page.

**CSV or Excel → Data agent.** The same paperclip sends tables to `POST /api/v1/chats/{id}/datasets` (`datasets.py`). The file is checked for size, rows and columns, then stored as a CSV in the chat's workspace.

## Deep mode: work that continues after the reply

Deep mode is for goals that need several agents, such as "research three laptops under ₹60k and write a report".

1. `deep_agent.reply()` creates a **run** in Postgres, linked to the chat, and yields its id. The reply is saved with status `running` and shows the proposed plan.
2. The **worker** (`worker.py`) is a separate process. It claims the run with a **lease**, a time-limited lock it renews while working, so a crashed worker's run is picked up again after the lease expires.
3. The worker drives the **LangGraph planner** (`graph.py`), which plans the steps and then waits for the user to **approve** the plan in the chat. The graph's state is saved in Postgres after every step.
4. After approval, the steps run the other agents' skills (`skills.py`) and the shopping research team.
5. When the run ends, `deliver()` writes the final answer and its sources into the chat message, in the same database transaction as the run's last status change, so the two can never disagree. The chat reloads that message. A PDF report can be saved from it (`reports.py`).

## Adding an agent

1. Write `backend/app/assistant/<name>_agent.py` with a `reply(history, content, chat_id)` generator that yields text pairs and `Event`s.
2. Add one `Agent(...)` line to `AGENTS` in `registry.py`. Its description is what the router reads when choosing it.
3. Add a prompt in `backend/prompts/` if it needs one.

The endpoint, streaming, saving and the UI work unchanged.
