# AI Workspace OS — Claude Code Instructions

## What this project is

A personal AI operating system for knowledge workers. Users interact via a single chat/dashboard
interface. An orchestrator classifies their intent, auto-generates a task definition and checklist,
then routes to the correct worker agent. Workers pull data from organisational tools via MCP servers
and return structured results. A scheduler runs recurring jobs (e.g. morning briefing at 7am).

---

## Stack

| Layer                      | Technology                                         |
| -------------------------- | -------------------------------------------------- |
| Backend language           | Python 3.11                                        |
| Backend framework          | FastAPI + uvicorn                                  |
| AI SDK                     | anthropic (latest)                                 |
| MCP servers                | mcp[cli] Python SDK                                |
| Database                   | SQLite via SQLModel                                |
| Scheduler                  | APScheduler 3.x                                    |
| HTTP client                | httpx (async)                                      |
| Frontend                   | React 18 + Vite (plain CSS modules, no UI library) |
| Package manager (backend)  | uv + pyproject.toml                                |
| Package manager (frontend) | npm                                                |

---

## Project structure

```
ai-workspace-os/
├── CLAUDE.md                        # This file — always read before doing anything
├── .env                             # Never commit — copy from .env.example
├── .env.example                     # Committed — all keys with placeholder values
├── .gitignore
├── README.md
├── pyproject.toml                   # Single source of truth for all backend dependencies
├── uv.lock                          # Committed — lockfile for reproducible installs
│
├── backend/
│   ├── main.py                      # FastAPI app, lifespan, CORS, route registration
│   ├── orchestrator.py              # Intent classifier + task definer + checklist generator
│   ├── models.py                    # SQLModel DB models (ScheduledJob, BriefingResult, TaskHistory)
│   ├── database.py                  # DB engine init, create_all, get_session
│   ├── scheduler.py                 # APScheduler setup, job registration, add_schedule()
│   │
│   ├── workers/
│   │   ├── __init__.py
│   │   ├── base.py                  # WorkerResult dataclass, BaseWorker ABC
│   │   ├── coding.py                # Coding worker — search, plan, code, QA, deploy check
│   │   ├── docs.py                  # Docs worker — fetch, connect dots, summarise
│   │   ├── search.py                # Search worker — fan out across Notion/Confluence/Slack
│   │   └── comms.py                 # Comms worker — Gmail + Slack follow-ups, draft replies
│   │
│   ├── mcp_servers/
│   │   ├── __init__.py
│   │   ├── notion_server.py         # Tools: search_notion, get_notion_page
│   │   ├── confluence_server.py     # Tools: search_confluence, get_confluence_page
│   │   ├── slack_server.py          # Tools: search_slack, get_thread, list_channels
│   │   └── gmail_server.py          # Tools: search_gmail, get_thread, list_unread
│   │
│   └── tests/
│       ├── __init__.py
│       ├── test_orchestrator.py
│       ├── test_workers.py
│       └── conftest.py              # Shared fixtures, mocked MCP responses
│
└── frontend/
    ├── index.html
    ├── vite.config.js
    ├── package.json
    └── src/
        ├── main.jsx
        ├── App.jsx
        ├── api.js                   # All fetch calls to backend — one central file
        ├── components/
        │   ├── MorningBriefing.jsx  # Daily summary — dot-coded items, scheduled time
        │   ├── ChatInterface.jsx    # Main chat — streams response, shows checklist inline
        │   ├── TaskChecklist.jsx    # Reusable checklist with step progress
        │   └── ScheduleManager.jsx  # Add/remove cron schedules
        └── styles/
            ├── App.module.css
            ├── MorningBriefing.module.css
            ├── ChatInterface.module.css
            └── ScheduleManager.module.css
```

---

## Environment variables

All secrets come from `.env` via `python-dotenv`. Never hardcode any value.

```bash
# Anthropic
ANTHROPIC_API_KEY=sk-ant-...

# Notion
NOTION_TOKEN=secret_...
NOTION_VERSION=2022-06-28

# Confluence
CONFLUENCE_BASE_URL=https://yourorg.atlassian.net/wiki
CONFLUENCE_EMAIL=you@yourorg.com
CONFLUENCE_API_TOKEN=...

# Slack
SLACK_BOT_TOKEN=xoxb-...

# Gmail (OAuth2)
GMAIL_CLIENT_ID=...
GMAIL_CLIENT_SECRET=...
GMAIL_REFRESH_TOKEN=...

# App
DATABASE_URL=sqlite:///./workspace_os.db
FRONTEND_URL=http://localhost:5173
```

Load in every Python file using:

```python
from dotenv import load_dotenv
import os
load_dotenv()
VALUE = os.getenv("KEY_NAME")
```

---

## Coding rules — always follow these

### General

- All FastAPI route handlers must be `async def`
- Use `httpx.AsyncClient` for all HTTP calls — never `requests`
- All dataclasses use Python `dataclasses` or `pydantic BaseModel` — never plain dicts for return types
- Type hint every function signature — parameters and return types
- Never use `print()` for logging — use Python `logging` module
- Handle all exceptions explicitly — never bare `except:` clauses

### FastAPI

- Use `lifespan` context manager for startup/shutdown (not deprecated `@app.on_event`)
- Return `JSONResponse` only when you need custom status codes — otherwise return typed Pydantic models
- Use `APIRouter` for each domain (orchestrator, workers, scheduler) and include in `main.py`
- Enable streaming for Claude responses using `StreamingResponse` + `stream=True`

### MCP servers

- Every MCP server runs as a standalone process via `stdio` transport
- Each server file is independently runnable: `python -m backend.mcp_servers.notion_server`
- Tools must have clear docstrings — Claude reads these to decide when to call them
- Return `{"content": [{"type": "text", "text": result}]}` format always

### Workers

- Every worker imports `WorkerResult` from `workers/base.py` and returns it
- Workers receive a `TaskDefinition` and return a `WorkerResult` — nothing else
- Workers must not call Claude directly — they pass the task + MCP servers to the Anthropic SDK
  and let Claude decide which tools to call
- Log which MCP tools were called and what they returned at DEBUG level

### Database

- All DB access goes through `get_session()` from `database.py`
- Use SQLModel for all models — never raw SQL
- Run `create_all` on startup via lifespan

### Frontend

- All API calls go through `src/api.js` — components never call `fetch` directly
- Use CSS modules — no inline styles, no global CSS except resets in `App.module.css`
- No external UI libraries — plain HTML elements + CSS modules only
- Stream Claude responses using `ReadableStream` from the fetch API

---

## Core data contracts

These are the canonical shapes everything must conform to. Never change field names.

### TaskDefinition

```python
@dataclass
class ChecklistItem:
    id: str           # e.g. "search_codebase"
    label: str        # e.g. "Search codebase for context"
    status: str       # "pending" | "in_progress" | "done" | "skipped"

@dataclass
class TaskDefinition:
    intent: str               # "coding" | "docs" | "search" | "comms" | "briefing"
    task_goal: str            # one sentence describing what needs to be done
    context: str              # any extra context extracted from the user message
    checklist: list[ChecklistItem]
```

### WorkerResult

```python
@dataclass
class WorkerResult:
    summary: str                      # main answer / output for the user
    checklist_progress: list[ChecklistItem]   # updated checklist with statuses
    raw_sources: list[dict]           # list of {source, title, url, snippet}
    draft_actions: list[dict]         # optional — e.g. [{type: "reply", to: "...", body: "..."}]
    error: str | None                 # None if successful
```

---

## Worker checklists — auto-generated per intent

When the orchestrator classifies intent, it must generate checklist items matching these templates.

### coding

1. `search_codebase` — Search codebase for relevant context
2. `plan_approach` — Plan the implementation approach
3. `write_code` — Write the code
4. `qa_check` — Run QA and tests
5. `deployment_check` — Verify deployment readiness

### docs

1. `fetch_notion` — Fetch relevant Notion pages
2. `fetch_confluence` — Fetch relevant Confluence pages
3. `fetch_slack` — Pull relevant Slack threads
4. `fetch_email` — Pull relevant email threads
5. `connect_dots` — Synthesise across all sources
6. `present_summary` — Format and return summary

### search

1. `classify_query` — Understand what is being asked
2. `fan_out` — Search across Notion, Confluence, Slack simultaneously
3. `rank_results` — Rank and deduplicate
4. `synthesise` — Combine into one coherent answer

### comms

1. `scan_gmail` — Find unread / stale email threads
2. `scan_slack` — Find unanswered Slack messages
3. `flag_urgent` — Identify what needs a reply today
4. `draft_replies` — Draft contextual replies
5. `await_approval` — Present drafts to user for approval before sending

### briefing

1. `run_comms` — Run the comms worker
2. `run_docs` — Run the docs worker
3. `run_coding` — Check any pending coding tasks
4. `compile_briefing` — Compile all results into morning summary
5. `save_to_db` — Persist to BriefingResult table

---

## API routes

| Method | Path                 | Description                                                        |
| ------ | -------------------- | ------------------------------------------------------------------ |
| GET    | `/health`            | Health check — returns `{"status": "ok"}`                          |
| POST   | `/chat`              | Main entry point — accepts `{message: str}`, streams back response |
| POST   | `/evaluate`          | Evaluates a task description against a checklist                   |
| GET    | `/briefing/latest`   | Returns most recent BriefingResult from DB                         |
| POST   | `/schedule`          | Adds a new scheduled job `{cron_expr: str, worker_type: str}`      |
| GET    | `/schedule`          | Lists all scheduled jobs                                           |
| DELETE | `/schedule/{job_id}` | Deletes a scheduled job                                            |
| GET    | `/tasks`             | Lists recent TaskHistory entries                                   |

---

## MCP server tools reference

### notion_server.py

- `search_notion(query: str) -> str` — Full-text search across all Notion pages
- `get_notion_page(page_id: str) -> str` — Returns full page as plain text

### confluence_server.py

- `search_confluence(query: str, space_key: str = None) -> str` — Search pages
- `get_confluence_page(page_id: str) -> str` — Returns page as plain text

### slack_server.py

- `search_slack(query: str) -> str` — Search messages across channels
- `get_slack_thread(channel: str, thread_ts: str) -> str` — Get full thread
- `list_unread_slack(channel: str = None) -> str` — List unread messages

### gmail_server.py

- `search_gmail(query: str) -> str` — Search emails (supports Gmail query syntax)
- `get_gmail_thread(thread_id: str) -> str` — Get full email thread as text
- `list_unread_gmail() -> str` — List unread emails with sender + subject

---

## Orchestrator system prompt

Use this exact system prompt when calling Claude to classify intent and generate the task definition:

```
You are the orchestrator of an AI workspace operating system.

Given a user message, you must return a JSON object with this exact shape:
{
  "intent": "<coding|docs|search|comms|briefing>",
  "task_goal": "<one sentence describing what needs to be done>",
  "context": "<any relevant context extracted from the message>",
  "checklist": [
    {"id": "<snake_case_id>", "label": "<human label>", "status": "pending"}
  ]
}

Rules:
- intent must be exactly one of: coding, docs, search, comms, briefing
- checklist must match the template for the classified intent exactly
- task_goal must be specific and actionable, not vague
- Return only valid JSON — no preamble, no markdown, no explanation
```

---

## Dependency management — uv

This project uses [uv](https://docs.astral.sh/uv/) for all Python dependency management.
**Never use `pip install` directly.** Always use `uv` so the lockfile stays in sync.

### pyproject.toml (root of project)

```toml
[project]
name = "ai-workspace-os"
version = "0.1.0"
description = "Personal AI operating system for knowledge workers"
requires-python = ">=3.11"

dependencies = [
    "fastapi>=0.111.0",
    "uvicorn[standard]>=0.29.0",
    "anthropic>=0.28.0",
    "mcp[cli]>=1.0.0",
    "sqlmodel>=0.0.19",
    "apscheduler>=3.10.4",
    "httpx>=0.27.0",
    "python-dotenv>=1.0.1",
    "pydantic>=2.7.0",
]

[project.optional-dependencies]
dev = [
    "pytest>=8.2.0",
    "pytest-asyncio>=0.23.0",
    "pytest-mock>=3.14.0",
    "httpx>=0.27.0",   # also used as AsyncClient in tests
    "ruff>=0.4.0",
]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.uv]
dev-dependencies = [
    "pytest>=8.2.0",
    "pytest-asyncio>=0.23.0",
    "pytest-mock>=3.14.0",
    "ruff>=0.4.0",
]

[tool.pytest.ini_options]
asyncio_mode = "auto"
testpaths = ["backend/tests"]

[tool.ruff]
line-length = 88
target-version = "py311"
```

### Common uv commands — use these, not pip

```bash
# First time setup — creates venv + installs everything from lockfile
uv sync

# Add a new dependency
uv add httpx

# Add a dev-only dependency
uv add --dev pytest-mock

# Remove a dependency
uv remove some-package

# Run any command inside the venv (no need to activate)
uv run uvicorn backend.main:app --reload --port 8000
uv run pytest backend/tests/ -v
uv run python -m backend.mcp_servers.notion_server

# Update all dependencies to latest allowed versions
uv lock --upgrade

# Sync after pulling changes (teammates / CI)
uv sync
```

> **Rule for Claude Code:** whenever you would write `pip install X`, write `uv add X` instead.
> Whenever you would write `python script.py`, write `uv run python script.py` instead.

---

## How to run

### First time setup

```bash
# Install uv if not already installed
curl -LsSf https://astral.sh/uv/install.sh | sh

# Clone and set up
git clone <repo>
cd ai-workspace-os
uv sync                          # creates .venv and installs all deps
cp .env.example .env             # then fill in real values
```

### Backend

```bash
uv run uvicorn backend.main:app --reload --port 8000
```

### MCP servers (each in a separate terminal, for local dev)

```bash
uv run python -m backend.mcp_servers.notion_server
uv run python -m backend.mcp_servers.slack_server
uv run python -m backend.mcp_servers.gmail_server
uv run python -m backend.mcp_servers.confluence_server
```

### Frontend

```bash
cd frontend
npm install
npm run dev   # runs on http://localhost:5173
```

### Tests

```bash
uv run pytest backend/tests/ -v
```

---

## What to build next (ordered priority)

1. `pyproject.toml` + `uv sync` — dependency setup, confirm venv works
2. `backend/main.py` — FastAPI app skeleton with all routes returning stubs
3. `backend/models.py` + `backend/database.py` — DB models and session setup
4. `backend/mcp_servers/notion_server.py` — First working MCP server
5. `backend/mcp_servers/` — Replicate pattern for Confluence, Slack, Gmail
6. `backend/orchestrator.py` — Intent classifier + checklist generator
7. `backend/workers/base.py` — WorkerResult + BaseWorker
8. `backend/workers/search.py` — First full worker (most impressive demo)
9. `backend/workers/comms.py` — Second worker
10. `backend/workers/docs.py` — Third worker
11. `backend/workers/coding.py` — Fourth worker
12. `backend/scheduler.py` — APScheduler + morning briefing job
13. `frontend/` — React app with all three components
14. `backend/tests/` — Integration tests with mocked MCPs
15. `README.md` — Setup guide + architecture overview
