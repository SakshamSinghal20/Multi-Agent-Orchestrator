# Multi-Agent Orchestrator walkthrough

**Target runtime 4:40.** Follow the visual cues and use saved results for the long-running steps. Times include brief screen transitions.

| Time | Show | Say |
|---|---|---|
| 0:00–0:25 | Landing, sign-in, then a Project | This is a multi-agent assistant with two interfaces. The React workspace handles chats, files, and Deep mode. The research dashboard handles shopping comparisons and price watches. Sign-in gives each user a private workspace. Related chats in a Project share instructions, PDFs, workspace files, and recent research. |
| 0:25–1:00 | Chat composer, agent choices, streamed reply | When I send a message, FastAPI checks the session, saves my message, and loads recent context. In Auto, the router picks one specialist. I can also choose it myself. Chat handles general questions. Search uses SearXNG and returns links. The backend streams status and text through Server-Sent Events and saves the reply with its sources or tool activity. |
| 1:00–1:50 | PDF citation, spreadsheet preview, then Files panel | When I upload a PDF, the app extracts text, splits it into passages with page numbers, and makes embeddings. PostgreSQL stores them through pgvector. A question retrieves nearby passages for the model, and the answer links to the source page. For spreadsheets, the model can interpret my question as a grouped calculation. Python does the arithmetic. Here the median for CS is 12 from values of 9 and 15. The Code agent can edit workspace files and run commands in a resource-limited Docker container with networking disabled. |
| 1:50–2:45 | Deep plan, Request changes, saved completed run | For a larger goal, I choose Deep. FastAPI records a run, and the worker generates a structured plan. The backend validates the tools, arguments, and dependencies. I can revise the plan and confirm the new version. The worker then uses LangGraph to execute steps in order. It renews a lease while working, and PostgreSQL checkpoints support recovery if the worker stops. For a laptop search, the shopping steps cover candidates, offers, specs, reviews, critique, and a recommendation. Code enforces the budget and the result can flag missing evidence. Email has a separate approval for the previewed message. |
| 2:45–3:40 | Database schema and HLD | PostgreSQL connects the whole system. The chats table links conversations to projects, and chat_messages stores text and links Deep replies to runs. Plans and steps store what the worker will execute and what happened. Audit events record changes, and checkpoints store where the graph can resume. Documents and document_chunks keep page references and vectors. Price observations build a history, and workspace files and reports live on disk. Alembic manages schema changes. The model layer can use a configured provider such as Groq or local Ollama. |
| 3:40–4:20 | Research comparison, watch history, reply editor | The research dashboard compares saved observations across runs. Price changes require matching product identities and dated observations. A price watch periodically checks a saved listing and raises an in-app alert at the target. Back in chat, I can edit a selected passage, review the proposed change, and export the accepted draft as Markdown or PDF. |
| 4:20–4:40 | Test output | The test cases exercise streaming, account isolation, document citations, spreadsheet calculations, plan revisions, and price watches. The integration tests use an isolated PostgreSQL database and controlled model or retailer responses, so I can show repeatable results during the viva. |

## Database screen

Use the existing Alembic-managed schema or an isolated demo database. In a database viewer, expand **chats**, **chat_messages**, **runs**, **plans**, **steps**, **audit_events**, **documents**, **document_chunks**, **price_watches**, and **price_checks**. Show relationships and column names. Avoid displaying actual account records.

## Demo prompts

- **Chat** — “Explain HTTPS in two sentences.”
- **Docs** — “What deadline is stated in the uploaded brief? Cite the page.”
- **Data** — Use columns `Branch,Package` with rows `CS,9`, `CS,15`, and `EE,8`. Ask for the median package by branch. Expected results are CS 12 and EE 8.
- **Deep** — “Find a programming and gaming laptop under ₹1 lakh.” From the plan card, request “Lower the budget to ₹80,000 and skip email.” Show the revised confirmation and move to a saved run to explain the outcome.

## Verified demo results

- **50 backend tests passed** across chat, PDF retrieval, spreadsheet analysis, Deep mode, reply editing, research history, and email approvals. Tests used an isolated PostgreSQL database and controlled model or retailer responses.
- **44 frontend tests passed** across the React assistant and research dashboard.
- The demo database was at Alembic revision `0021`. A direct PostgreSQL query confirmed pgvector and the tables listed above, including LangGraph checkpoints.
