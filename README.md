# Multi-Agent Task Orchestrator

A workspace for chatting with specialist AI agents and running research jobs you can review before they execute. Ask a question, work with PDFs and spreadsheets, run code in a sandbox, or use Deep mode to plan a longer task.

[Open the live app](https://139-84-153-54.sslip.io/) · [Quick start](#quick-start) · [Architecture](docs/architecture.md) · [Benchmarks](docs/benchmarks/README.md) · [Operations guide](docs/operations.md)

[![Orchestrator walkthrough preview showing the assistant landing page](docs/media/walkthrough-preview.png)](docs/media/walkthrough.mp4)

**Watch the walkthrough · 1 min 28 sec.** A silent, captioned recording of chat, spreadsheet analysis, plan approval, document editing, PostgreSQL queries, and test results. The recording uses controlled model and search responses. [Video file](docs/media/walkthrough.mp4) · [Viva script](docs/viva-walkthrough.md)

## What you can do

| Mode | What it does | Try it |
| --- | --- | --- |
| **Auto** | Routes a message to an available specialist. | “Which agent should handle questions about this PDF?” |
| **Chat** | Explains concepts and helps with writing. | “Explain HTTPS in two sentences.” |
| **Search** | Retrieves web pages and cites sources in the answer. | “Find Python’s official pathlib documentation.” |
| **Docs** | Retrieves passages from uploaded PDFs and cites the page. | “What deadline is stated in the attached brief?” |
| **Data** | Calculates grouped statistics from CSV or Excel and exports results. | “Find the median package by department.” |
| **Code** | Edits workspace files and runs commands in an isolated Docker sandbox. | “Write and run a script that sums these numbers.” |
| **Deep** | Proposes a plan, waits for confirmation, then runs dependent steps in the background. | “Compare Notion and Obsidian for a student and recommend one.” |

Use **Projects** to share files and instructions across related chats. Open an assistant reply in the **document editor** to review revisions and export Markdown or PDF. The **research dashboard** at `/research` can compare products and saved runs, track a retailer listing, and show price alerts. Sending a shopping report by email requires a separate approval.

## How it works

```mermaid
flowchart LR
    UI["Assistant and research dashboard"] --> API["FastAPI"]
    API --> ROUTER["Router and specialist agents"]
    API --> DB[("PostgreSQL and pgvector")]
    ROUTER --> TOOLS["LLM, search, PDF retrieval, data and sandbox"]
    DB --> WORKER["Background worker and LangGraph"]
    WORKER --> TOOLS
    WORKER --> DB
    API -->|Stream replies and show run state| UI
```

Ordinary chat replies stream over Server-Sent Events. Deep mode saves a versioned plan and pauses for review. Once approved, a worker executes the steps and writes results and checkpoints to PostgreSQL. The UI can reload the run after the browser closes. [Read the end-to-end architecture walkthrough](docs/architecture.md)

## Quick start

Install Docker with Compose, then copy [`.env.example`](.env.example) to `.env` in the repository root.

1. Set your model in `.env`. For a hosted model, use `LLM_MODEL=groq:openai/gpt-oss-120b` and set `GROQ_API_KEY`. For local inference, run Ollama with the model named in `LLM_MODEL`.
2. From the repository root, start the app and its dependencies.

   ```sh
   docker compose -f compose.yaml -f compose.app.yaml up -d --build
   ```

3. Open [the assistant](http://127.0.0.1:8000/) or [the research dashboard](http://127.0.0.1:8000/research). Use [Mailpit](http://127.0.0.1:8025/) to inspect development emails.

For native development, see the [Windows and macOS/Linux instructions](docs/operations.md#setup). Code execution requires the sandbox image and a Docker connection for native development, or the [host-side broker](docs/operations.md#setup) for production Compose.

## Evaluation

The repository includes fixed test sets and saved results for routing, document retrieval, spreadsheet analysis, and other agents. Each benchmark report records its dataset, model, scoring method, and failure cases. [Agent benchmark reports](docs/benchmarks/README.md) · [Shopping evaluation guide](backend/evals/README.md)

```sh
npm --prefix web test
npm --prefix research test
```

Backend tests use an isolated PostgreSQL test database. [Backend test setup](docs/operations.md#test) · [GitHub Actions](https://github.com/SakshamSinghal20/Multi-Agent-Orchestrator/actions)

## Repository map

| Path | Contains |
| --- | --- |
| [`web/`](web/) | React assistant, agent picker, projects, document editor, and file workspace |
| [`research/`](research/) | Shopping dashboard, run history, comparisons, and watches |
| [`backend/`](backend/) | FastAPI, agent implementations, worker, migrations, and evaluations |
| [`infra/`](infra/) | SearXNG configuration, Caddy HTTPS proxy, and the Code sandbox |
| [`docs/`](docs/) | Architecture, operations, and benchmark reports |
