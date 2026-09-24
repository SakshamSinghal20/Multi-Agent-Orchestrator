# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

Python, FastAPI, SQLAlchemy, PostgreSQL for deployment, SQLite for local development, and a browser interface built with HTML, CSS, and JavaScript. The project documents specify Python, FastAPI, and PostgreSQL; the local fallback and frontend implementation are choices for this first build.

## Users

An operator submits a goal, reviews a plan, follows execution, and decides whether to approve an external action. A reviewer needs to see the exact action before it runs.

## Product purpose

Turn a natural language goal into a reviewable plan, execute registered steps, and record each decision and result. The first workflow researches three pricing sources, creates a report, and prepares an email.

## Operating context

The operator uses a browser. An API stores runs and decisions. A worker plans and executes steps. Provider adapters generate plans, retrieve sources, and deliver messages. The browser refreshes state from the API.

## Capabilities and constraints

The first build covers run creation, plan review, sequential execution, persisted events, exact action approval, and one delivery attempt. Demo delivery writes to a local outbox. SMTP delivery requires configuration and explicit approval. The broader document pack places vector memory, replay, parallel scheduling, and extra verticals outside the initial workflow.

## Evidence on hand

The project specification, PRD, complete documentation, and a 15 step sequence diagram supplied by the user.

## Product principles

- Show the operator the current state and the next decision.
- Validate plans and tool inputs before execution.
- Bind approval to the action payload the provider receives.
- Preserve an ordered history of the run.
