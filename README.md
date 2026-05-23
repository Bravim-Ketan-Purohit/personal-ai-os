# AI Workspace OS

A personal AI operating system for knowledge workers. You interact through a single chat interface — the system classifies your intent, routes to the right AI agent, fans out to your connected tools (Gmail, Slack, GitHub, Notion, Confluence, Google Calendar, and your own codebase), and streams back a structured response with a live step-by-step checklist.

---

## Table of Contents

1. [What it does](#what-it-does)
2. [Features and Use Cases](#features-and-use-cases)
3. [Architecture Overview](#architecture-overview)
4. [Tech Stack](#tech-stack)
5. [Setup](#setup)
6. [Environment Variables](#environment-variables)
7. [Running the Application](#running-the-application)
8. [API Routes](#api-routes)
9. [Code Structure](#code-structure)
10. [Data Contracts](#data-contracts)
11. [SSE Event Protocol](#sse-event-protocol)

---

## What it does

You type a message like *"check my emails and github issues"* or *"implement issue #3 in my repo"*. The system:

1. Calls Claude to classify your intent and generate a task checklist
2. Routes to the correct worker agent (comms, coding, search, docs, or briefing)
3. Spins up specialist AI agents per data source in parallel (one agent per source)
4. Each agent uses MCP (Model Context Protocol) servers to call live APIs
5. Results are synthesised into a single markdown response
6. Everything streams back to the UI as Server-Sent Events with live checklist progress

---

## Features and Use Cases

### Comms — Manage your communications
**Trigger phrases:** "check my emails", "what needs a reply", "check my inbox and github issues"

- Scans your Gmail inbox for unread and stale threads
- Scans Slack for unanswered messages and direct mentions
- Lists open GitHub issues and PRs with detailed summaries
- Drafts contextual replies for each thread needing attention
- Only fetches the sources you name — say "emails and github" and Slack stays silent

**Example:** *"check my emails and github, list down the open issues with a summary of the first 3"*

---

### Coding — Implement tasks in your codebase
**Trigger phrases:** "implement issue #1", "fix the bug in...", "write tests for...", "refactor..."

- Searches your configured workspace codebase for relevant context
- Plans the implementation approach
- Writes complete, production-ready code for every file that needs to change
- Runs your test suite and reports results
- Reviews deployment readiness (new env vars, migrations, dependency changes)
- Writes all changed files directly to your active workspace on disk

**Example:** *"implement the local environment setup scripts from issue #1"*

---

### Search — Find information across your org
**Trigger phrases:** "find anything about...", "search for...", "look up..."

- Fans out simultaneously to Notion, Confluence, Slack, Gmail, and GitHub
- Only searches the sources you name; searches all if none specified
- Ranks and deduplicates findings
- Synthesises everything into a single coherent answer with source citations

**Example:** *"find all documentation about the auth system"*

---

### Docs — Deep-dive into documentation
**Trigger phrases:** "summarise the docs for...", "what does the onboarding say about...", "find the architecture doc"

- Fetches relevant pages from Notion and Confluence
- Pulls related Slack threads and email chains
- Synthesises all sources into a structured markdown document with section headers per source and a cross-source synthesis section

**Example:** *"summarise the Notion docs about our API design"*

---

### Briefing — Morning summary of everything
**Trigger phrases:** "morning briefing", "daily summary", "catch me up", "what happened while I was away"

- Runs the comms worker (Gmail + Slack)
- Runs the docs worker (Notion + Confluence)
- Checks pending coding tasks
- Compiles everything into a single morning briefing document
- Persists the result to the database for retrieval later

**Example:** *"give me my morning briefing"*

---

### Scheduled Jobs
- Add recurring jobs on any cron schedule via the Schedules tab
- The morning briefing runs automatically at 07:00 UTC every day
- Jobs persist in the database and survive server restarts

---

## Architecture Overview

```
User message
     │
     ▼
┌─────────────────────────────────────────────────────────────┐
│  FastAPI  /chat  →  orchestrate()                            │
│                                                             │
│  1. classify_intent()  ←──  Claude (non-streaming call)      │
│     Returns: intent, task_goal, checklist, sources[]        │
│                                                             │
│  2. _route_to_worker()  →  Worker (async generator)         │
│                                                             │
│  3. Worker fans out to specialist agents in parallel        │
│     ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌──────────┐   │
│     │GmailAgent│ │SlackAgent│ │GithubAgt │ │NotionAgt │   │
│     └────┬─────┘ └────┬─────┘ └────┬─────┘ └────┬─────┘   │
│          │             │             │             │         │
│          ▼             ▼             ▼             ▼         │
│     MCP Server    MCP Server    MCP Server    MCP Server    │
│     (gmail)       (slack)       (github)      (notion)      │
│          │             │             │             │         │
│          └─────────────┴─────────────┴─────────────┘        │
│                              │                              │
│  4. _synthesize()  ←──  Claude combines agent summaries     │
│                                                             │
│  5. Yields SSE events → StreamingResponse → Frontend        │
└─────────────────────────────────────────────────────────────┘
```

Each MCP server runs as a separate subprocess communicating over stdio. The worker opens connections to all required servers, registers their tools with Claude, and runs an agentic loop where Claude calls tools as needed.

---

## Tech Stack

| Layer | Technology |
|---|---|
| Backend language | Python 3.11+ |
| Backend framework | FastAPI + uvicorn |
| AI SDK | `anthropic` (claude-sonnet-4-6) |
| MCP servers | `mcp[cli]` Python SDK + FastMCP |
| Database | SQLite via SQLModel |
| Scheduler | APScheduler 3.x (AsyncIO) |
| HTTP client | `httpx` (async only) |
| Frontend | React 18 + Vite |
| Styling | Tailwind CSS |
| Package manager (backend) | `uv` |
| Package manager (frontend) | `npm` |

---

## Setup

### Prerequisites

- Python 3.11+
- Node.js 18+
- [uv](https://docs.astral.sh/uv/) — Python package manager

```bash
# Install uv (if not already installed)
curl -LsSf https://astral.sh/uv/install.sh | sh
```

### Installation

```bash
# Clone the repo
git clone <repo-url>
cd mcp-project

# Install all backend dependencies
uv sync

# Copy and fill in environment variables
cp .env.example .env
# Edit .env with your API keys (see Environment Variables section below)

# Install frontend dependencies
cd frontend
npm install
cd ..
```

### OAuth Connections

Connect your tools through the **Config tab** in the UI:

| Service | How to connect |
|---|---|
| **GitHub** | Click "Connect GitHub" → OAuth flow → set target repo in Config |
| **Notion** | Click "Connect Notion" → OAuth flow (requires `NOTION_CLIENT_ID` + `NOTION_CLIENT_SECRET` in `.env`) |
| **Google (Gmail + Calendar)** | Click "Connect Google" → OAuth flow (requires `GOOGLE_CLIENT_ID` + `GOOGLE_CLIENT_SECRET` in `.env`) |
| **Slack** | Add `SLACK_BOT_TOKEN` directly to `.env` |
| **Confluence** | Add `CONFLUENCE_BASE_URL`, `CONFLUENCE_EMAIL`, `CONFLUENCE_API_TOKEN` to `.env` |

### Codebase Workspace

To use the **coding** intent:

1. Go to **Config → Workspaces**
2. Add the absolute path to the codebase you want the agent to work on
3. Click **Activate** to set it as the active workspace

The coding worker reads files from and writes files to this path.

---

## Environment Variables

Copy `.env.example` to `.env` and fill in your values. Never commit `.env`.

```bash
# Anthropic (required for all features)
ANTHROPIC_API_KEY=sk-ant-...

# Notion OAuth app credentials (required for Notion connect button)
NOTION_CLIENT_ID=...
NOTION_CLIENT_SECRET=...
# Internal token used directly by the MCP server (set automatically after OAuth)
NOTION_TOKEN=...
NOTION_VERSION=2022-06-28

# Confluence (direct API key — no OAuth)
CONFLUENCE_BASE_URL=https://yourorg.atlassian.net/wiki
CONFLUENCE_EMAIL=you@yourorg.com
CONFLUENCE_API_TOKEN=...

# Slack (Bot Token from your Slack app)
SLACK_BOT_TOKEN=xoxb-...

# GitHub OAuth app credentials (required for GitHub connect button)
GITHUB_CLIENT_ID=...
GITHUB_CLIENT_SECRET=...

# Google OAuth app credentials (required for Gmail + Calendar connect button)
GOOGLE_CLIENT_ID=...
GOOGLE_CLIENT_SECRET=...
# Legacy refresh-token path (optional — OAuth flow is preferred)
GMAIL_CLIENT_ID=...
GMAIL_CLIENT_SECRET=...
GMAIL_REFRESH_TOKEN=...

# App URLs
DATABASE_URL=sqlite:///./workspace_os.db
FRONTEND_URL=http://localhost:5173
BACKEND_URL=http://localhost:8000
```

---

## Running the Application

```bash
# Backend (from project root)
uv run uvicorn backend.main:app --reload --port 8000

# Frontend (in a separate terminal)
cd frontend
npm run dev
# Runs at http://localhost:5173
```

The MCP servers are started automatically as subprocesses by the workers — you do not need to run them manually.

To run MCP servers standalone for debugging:
```bash
uv run python -m backend.mcp_servers.notion_server
uv run python -m backend.mcp_servers.slack_server
uv run python -m backend.mcp_servers.gmail_server
uv run python -m backend.mcp_servers.github_server
uv run python -m backend.mcp_servers.confluence_server
uv run python -m backend.mcp_servers.calendar_server
uv run python -m backend.mcp_servers.codebase_server
```

### Tests

```bash
uv run pytest backend/tests/ -v
```

---

## API Routes

| Method | Path | Description |
|---|---|---|
| `GET` | `/health` | Health check — returns `{"status": "ok"}` |
| `POST` | `/chat` | Main entry — streams SSE response for a user message |
| `POST` | `/evaluate` | Evaluate a task_goal against a checklist |
| `GET` | `/briefing/latest` | Most recent BriefingResult from DB |
| `POST` | `/schedule` | Add a scheduled job `{cron_expr, worker_type}` |
| `GET` | `/schedule` | List all scheduled jobs |
| `DELETE` | `/schedule/{job_id}` | Delete a scheduled job |
| `GET` | `/tasks` | List recent TaskHistory entries |
| `GET` | `/workspace` | List all workspaces |
| `POST` | `/workspace` | Create a workspace `{name, path, description}` |
| `POST` | `/workspace/{id}/activate` | Set a workspace as active |
| `DELETE` | `/workspace/{id}` | Delete a workspace |
| `GET` | `/workspace/browse` | Browse filesystem for path picker |
| `GET` | `/auth/github` | Start GitHub OAuth flow |
| `GET` | `/auth/github/callback` | GitHub OAuth callback |
| `GET` | `/auth/github/status` | GitHub connection status |
| `POST` | `/auth/github/repo` | Set target repo `{repo_owner, repo_name}` |
| `GET` | `/auth/github/repos` | List repos for authenticated GitHub user |
| `DELETE` | `/auth/github` | Disconnect GitHub |
| `GET` | `/auth/notion` | Start Notion OAuth flow |
| `GET` | `/auth/notion/callback` | Notion OAuth callback |
| `GET` | `/auth/notion/status` | Notion connection status |
| `DELETE` | `/auth/notion` | Disconnect Notion |
| `GET` | `/auth/google` | Start Google OAuth flow (Gmail + Calendar) |
| `GET` | `/auth/google/callback` | Google OAuth callback |
| `GET` | `/auth/google/status` | Google connection status |
| `DELETE` | `/auth/google` | Disconnect Google |

---

## Code Structure

```
mcp-project/
├── .env                        # Secrets — never commit
├── .env.example                # Template for all required keys
├── pyproject.toml              # Backend dependencies (uv)
├── uv.lock                     # Lockfile
│
├── backend/
│   ├── main.py                 # FastAPI app, all routes, OAuth flows
│   ├── orchestrator.py         # Intent classification + worker routing
│   ├── models.py               # SQLModel database models
│   ├── database.py             # DB engine setup and session factory
│   ├── scheduler.py            # APScheduler setup and job management
│   │
│   ├── workers/
│   │   ├── base.py             # BaseWorker ABC + WorkerResult dataclass
│   │   ├── agents.py           # Specialist agent classes (one per source)
│   │   ├── coding.py           # Coding worker
│   │   ├── comms.py            # Comms worker
│   │   ├── docs.py             # Docs worker
│   │   └── search.py           # Search worker
│   │
│   └── mcp_servers/
│       ├── notion_server.py    # Notion MCP tools
│       ├── confluence_server.py # Confluence MCP tools
│       ├── slack_server.py     # Slack MCP tools
│       ├── gmail_server.py     # Gmail MCP tools
│       ├── github_server.py    # GitHub MCP tools
│       ├── calendar_server.py  # Google Calendar MCP tools
│       └── codebase_server.py  # Local codebase MCP tools
│
└── frontend/
    ├── src/
    │   ├── App.jsx             # Root component + tab navigation
    │   ├── api.js              # All fetch/SSE calls to backend
    │   ├── main.jsx            # React entry point
    │   └── components/
    │       ├── ChatInterface.jsx   # Main chat with streaming + checklist
    │       ├── MorningBriefing.jsx # Briefing viewer
    │       ├── ScheduleManager.jsx # Add/remove cron schedules
    │       ├── TaskChecklist.jsx   # Reusable step-progress component
    │       └── Config.jsx          # OAuth connections + workspace manager
    └── vite.config.js
```

---

### `backend/main.py`

FastAPI application entry point. Registers all routes, configures CORS, and manages startup/shutdown via the `lifespan` context manager.

**Key items:**

| Name | Type | Description |
|---|---|---|
| `lifespan` | async context manager | Runs `create_db_tables()` and `start_scheduler()` on startup; `stop_scheduler()` on shutdown |
| `app` | `FastAPI` | Application instance with CORS middleware allowing `FRONTEND_URL` |
| `ChatRequest` | Pydantic model | `{ message: str }` |
| `ScheduleRequest` | Pydantic model | `{ cron_expr: str, worker_type: str }` |
| `chat()` | route `POST /chat` | Calls `orchestrate()` and returns a `StreamingResponse` with SSE |
| `get_health()` | route `GET /health` | Returns `{"status": "ok"}` |
| `get_latest_briefing()` | route `GET /briefing/latest` | Returns most recent `BriefingResult` from DB |
| `get_tasks()` | route `GET /tasks` | Returns last 50 `TaskHistory` entries |
| `add_schedule()` | route `POST /schedule` | Creates a `ScheduledJob` and registers it with APScheduler |
| `list_schedules()` | route `GET /schedule` | Lists all active scheduled jobs |
| `delete_schedule()` | route `DELETE /schedule/{id}` | Removes a job from APScheduler and DB |
| `workspace_*` routes | routes `GET/POST/DELETE /workspace` | CRUD for workspace configurations |
| `github_auth_start()` | route `GET /auth/github` | Redirects to GitHub OAuth authorization page |
| `github_auth_callback()` | route `GET /auth/github/callback` | Exchanges code for token, stores in `GithubConfig` |
| `notion_auth_start()` | route `GET /auth/notion` | Redirects to Notion OAuth authorization page |
| `notion_auth_callback()` | route `GET /auth/notion/callback` | Exchanges code for token, stores in `NotionConfig` |
| `google_auth_start()` | route `GET /auth/google` | Redirects to Google OAuth (Gmail + Calendar scopes) |
| `google_auth_callback()` | route `GET /auth/google/callback` | Exchanges code for token, stores in `GoogleConfig` |

---

### `backend/orchestrator.py`

The brain of the system. Classifies user intent with a Claude call and routes to the right worker.

**Key items:**

| Name | Type | Description |
|---|---|---|
| `ChecklistItem` | dataclass | `{ id, label, status }` — one step in a task |
| `TaskDefinition` | dataclass | `{ intent, task_goal, context, checklist, sources }` — full task spec |
| `CHECKLIST_TEMPLATES` | dict | Fixed checklist templates for each intent (coding, docs, search, comms, briefing) |
| `SYSTEM_PROMPT` | str | Orchestrator system prompt injected with checklist templates and disambiguation rules |
| `classify_intent(message)` | async function | Calls Claude to parse a user message into a `TaskDefinition`; validates intent and checklist IDs against templates |
| `_route_to_worker(task, session)` | async generator | Maps intent → worker class and yields all SSE events from `worker.run()` |
| `orchestrate(message, session)` | async generator | Full pipeline: classify → persist to DB → route → emit SSE → update DB |
| `evaluate_task(task_goal, checklist)` | async function | Uses Claude to evaluate which checklist items are addressed by a task goal |

---

### `backend/models.py`

All SQLModel database models. Each class maps to a SQLite table.

| Model | Table | Purpose |
|---|---|---|
| `ScheduledJob` | `scheduledjob` | Cron-scheduled worker runs — `cron_expr`, `worker_type`, `is_active` |
| `BriefingResult` | `briefingresult` | Persisted morning briefing output — `summary`, `raw_json` |
| `TaskHistory` | `taskhistory` | Log of every chat request — `intent`, `task_goal`, `status`, timing |
| `Workspace` | `workspace` | Codebase paths for the coding worker — `name`, `path`, `is_active` |
| `GithubConfig` | `githubconfig` | Stored GitHub OAuth token + configured `repo_owner`/`repo_name` |
| `NotionConfig` | `notionconfig` | Stored Notion OAuth token + workspace metadata |
| `GoogleConfig` | `googleconfig` | Stored Google OAuth tokens (Gmail + Calendar) with auto-refresh |

---

### `backend/database.py`

Database session management.

| Name | Description |
|---|---|
| `engine` | SQLite engine created from `DATABASE_URL` env var |
| `create_db_tables()` | Calls `SQLModel.metadata.create_all(engine)` — called on startup |
| `get_session()` | FastAPI dependency that yields a `Session` and auto-closes it |

---

### `backend/scheduler.py`

APScheduler integration for recurring jobs.

| Name | Description |
|---|---|
| `_scheduler` | `AsyncIOScheduler` singleton (UTC timezone) |
| `start_scheduler()` | Starts APScheduler; registers morning briefing job at `0 7 * * *`; loads all active `ScheduledJob` rows from DB |
| `stop_scheduler()` | Graceful shutdown |
| `register_job(job)` | Adds a `ScheduledJob` to APScheduler with a `CronTrigger` |
| `unregister_job(job_id)` | Removes a job from APScheduler by DB id |
| `_drain_worker(worker)` | Consumes a worker's async generator to completion; returns `(summary, error)` |
| `_run_morning_briefing()` | Scheduled job — runs BriefingWorker and persists result to `BriefingResult` |

---

### `backend/workers/base.py`

Abstract base class that all workers inherit from. Provides the Claude + MCP agentic loop, SSE event helpers, and MCP spec builders.

| Name | Description |
|---|---|
| `WorkerResult` | dataclass — `{ summary, checklist_progress, raw_sources, draft_actions, error }` |
| `_sse(event, data)` | Formats a single SSE frame string |
| `_parse_sse(event_str)` | Parses an SSE frame back to `(event_type, data_dict)` |
| `BaseWorker.__init__` | Takes `TaskDefinition` + DB `Session`; copies checklist to mutable list |
| `BaseWorker.run()` | Abstract async generator — subclasses implement this |
| `_step_event(step_id, status)` | Mutates checklist item status and returns SSE checklist event |
| `_text_event(content)` | Returns SSE text event |
| `_result_event(result)` | Returns SSE result event from a `WorkerResult` |
| `_make_result(summary, ...)` | Builds a successful `WorkerResult` |
| `_make_error_result(error)` | Builds an error `WorkerResult`; marks pending steps as skipped |
| `_call_claude_with_tools(...)` | Core agentic loop — connects MCP servers, runs tool-use turns, yields SSE text events; populates `self._tool_calls_log` |
| `_mcp_spec(module)` | Returns `(python_exe, ["-m", module])` spec for an MCP server subprocess |
| `_mcp_spec_with_env(module, env)` | Like `_mcp_spec` but merges extra env vars into a 3-tuple |
| `_google_token()` | Returns valid Google OAuth access token from DB; auto-refreshes if expired |
| `_gmail_spec()` | Returns MCP spec for gmail_server, injecting OAuth token if available |
| `_calendar_spec()` | Returns MCP spec for calendar_server, or `None` if Google not connected |
| `_notion_spec()` | Returns MCP spec for notion_server, injecting OAuth token if available |
| `_github_spec()` | Returns MCP spec for github_server, or `None` if GitHub not configured |
| `_run_agents(sources, ...)` | Builds specs for all requested sources, runs specialist agents in parallel with `asyncio.gather`, returns list of `AgentResult` |
| `_synthesize(agent_results, ...)` | Non-streaming Claude call that combines multiple agent summaries into one markdown answer |

---

### `backend/workers/agents.py`

One specialist agent class per data source. Each agent runs an independent Claude agentic loop against a single MCP server.

| Name | Description |
|---|---|
| `AgentResult` | dataclass — `{ source, summary, raw_items, draft_actions, error }` |
| `_extract_draft_actions(text)` | Fence-based JSON extraction; finds the last `json` code block with `draft_actions` key |
| `_call_agent(system_prompt, user_message, mcp_spec, api_key, max_iterations=8)` | Core single-server agentic loop using `stdio_client`; returns `(full_text, tool_calls_log)` |
| `GmailAgent` | Scans inbox, identifies threads needing attention, drafts replies |
| `SlackAgent` | Scans channels for unread messages and mentions, drafts replies |
| `GithubAgent` | Lists all open issues and PRs; fetches full details for first 3 issues |
| `NotionAgent` | Searches Notion pages and fetches full content of most relevant results |
| `ConfluenceAgent` | Searches Confluence and fetches relevant page content |
| `CalendarAgent` | Lists upcoming calendar events for next 7 days, grouped by day |

Each agent class has:
- `SYSTEM_PROMPT` — scoped exclusively to its data source
- `run(task_goal, context, mcp_spec) -> AgentResult` — calls `_call_agent` and wraps result

---

### `backend/workers/coding.py`

Implements coding tasks: searches your codebase, plans, writes files, runs tests, checks deployment readiness.

| Name | Description |
|---|---|
| `CODING_SYSTEM_PROMPT` | Instructs Claude to search, plan (text only), then output ALL code exclusively in the final JSON block |
| `_extract_code_actions(text)` | Fence-based extraction — finds the last `json` block with `code_changes` key; validates each entry has `type`, `file_path`, `content` |
| `_build_coding_sources(tool_calls_log)` | Converts MCP tool call log into `raw_sources` list for the UI |
| `CodingWorker._active_workspace()` | Returns the active `Workspace` DB row, or `None` |
| `CodingWorker._apply_code_changes(code_actions, workspace_root)` | Writes each code change to disk; validates paths stay within workspace root; makes `.sh`/`.bash` files executable; returns `(written_paths, failed_paths)` |
| `CodingWorker.run()` | Full async generator: validates workspace → runs Claude with codebase MCP tools (`max_tokens=8192`) → extracts code changes → writes to workspace → emits checklist events |

---

### `backend/workers/comms.py`

Manages communications: email, Slack, and GitHub.

| Name | Description |
|---|---|
| `_COMMS_DEFAULT_SOURCES` | `["gmail", "slack"]` — GitHub excluded unless user explicitly asks |
| `_build_raw_sources(agent_results)` | Converts agent raw_items to `raw_sources` shape |
| `_combined_summary(agent_results)` | Concatenates agent summaries under `## SourceName` headers |
| `CommsWorker.run()` | Marks `scan_gmail`/`scan_slack` in_progress or skipped based on `task.sources`; runs selected agents in parallel; aggregates all `draft_actions`; emits reply previews |

---

### `backend/workers/search.py`

Fans out search queries across all org knowledge sources simultaneously.

| Name | Description |
|---|---|
| `_SEARCH_DEFAULT_SOURCES` | `["notion", "confluence", "slack", "gmail", "github"]` |
| `_build_raw_sources(agent_results)` | Deduplicates and converts agent items to `raw_sources` |
| `SearchWorker.run()` | classify_query → fan_out (parallel agents) → rank_results (build raw_sources) → synthesise (single Claude call combining all summaries) |

---

### `backend/workers/docs.py`

Fetches deep documentation from Notion, Confluence, Slack, and Gmail in parallel and synthesises into a unified document.

| Name | Description |
|---|---|
| `_DOCS_DEFAULT_SOURCES` | `["notion", "confluence", "slack", "gmail"]` |
| `_STEP_TO_SOURCE` | Maps checklist step IDs to source names |
| `_build_raw_sources(agent_results)` | Deduplicates and converts agent items to `raw_sources` |
| `DocsWorker.run()` | Marks fetch steps in_progress/skipped → runs agents in parallel → marks steps done/skipped → synthesise (connect_dots step) → present_summary |

---

### `backend/mcp_servers/notion_server.py`

MCP server that exposes Notion search and page reading as tools.

| Tool / Function | Description |
|---|---|
| `search_notion(query)` | Full-text search across all Notion pages; paginates; returns title, ID, URL, last-edited |
| `get_notion_page(page_id)` | Fetches full page content recursively (blocks, headings, lists, code, callouts) and returns as plain text |
| `_headers()` | Builds Notion API auth headers from `NOTION_TOKEN` env var |
| `_rich_text_to_str(rich_text)` | Concatenates `plain_text` from a Notion rich_text array |
| `_block_to_line(block, indent, counter)` | Converts a single Notion block to a markdown-style text line |
| `_fetch_all_children(block_id, client, indent, max_depth)` | Recursively paginates and fetches all child blocks up to `max_depth=3` |
| `_extract_title(properties)` | Finds the title field in a page's properties dict |

---

### `backend/mcp_servers/confluence_server.py`

MCP server for Confluence documentation search and retrieval.

| Tool | Description |
|---|---|
| `search_confluence(query, space_key=None)` | CQL search across Confluence pages; supports optional space filter |
| `get_confluence_page(page_id)` | Fetches page title, URL, and HTML content converted to plain text |

---

### `backend/mcp_servers/slack_server.py`

MCP server for Slack message search and thread reading.

| Tool | Description |
|---|---|
| `search_slack(query)` | Searches messages across all accessible channels |
| `get_slack_thread(channel, thread_ts)` | Fetches all replies in a thread |
| `list_unread_slack(channel=None)` | Lists recent unread messages (optional channel filter) |

---

### `backend/mcp_servers/gmail_server.py`

MCP server for Gmail search and thread reading.

| Tool | Description |
|---|---|
| `search_gmail(query)` | Searches emails using Gmail query syntax (e.g. `from:boss@co.com is:unread`) |
| `get_gmail_thread(thread_id)` | Fetches all messages in a thread as plain text |
| `list_unread_gmail()` | Lists unread emails with sender, subject, and snippet |

---

### `backend/mcp_servers/github_server.py`

MCP server for GitHub issues and pull requests.

| Tool | Description |
|---|---|
| `list_issues(state, per_page)` | Lists issues in the configured repo |
| `get_issue(issue_number)` | Full issue details: body, labels, assignees, comments |
| `list_pull_requests(state)` | Lists PRs with author, branch, and review status |
| `search_issues(query)` | Searches issues and PRs by keyword |

---

### `backend/mcp_servers/calendar_server.py`

MCP server for Google Calendar event reading.

| Tool | Description |
|---|---|
| `list_events(calendar_id, days_ahead)` | Lists events for the next N days |
| `get_event(calendar_id, event_id)` | Full event details: attendees, description, location, meeting link |

---

### `backend/mcp_servers/codebase_server.py`

MCP server for reading and searching a local codebase. The coding worker points this at the active workspace via the `WORKSPACE_PATH` env var.

| Tool | Description |
|---|---|
| `search_files(pattern, path=None)` | Regex search across all non-excluded files; returns matching lines with file path and line number |
| `read_file(path)` | Reads a file (sandboxed to workspace root); caps at 300 lines |
| `list_directory(path=None)` | Lists files and subdirectories at a given path |
| `run_tests(path=None)` | Runs `pytest` and returns stdout/stderr output |

---

## Frontend

### `src/api.js`

All backend communication in one file. Components never call `fetch` directly.

| Export | Description |
|---|---|
| `streamChat(message)` | Async generator that streams SSE events from `POST /chat`; yields `{ type, data }` |
| `checkHealth()` | `GET /health` |
| `getLatestBriefing()` | `GET /briefing/latest` |
| `getSchedules()` / `addSchedule()` / `deleteSchedule()` | Schedule CRUD |
| `getTasks()` | `GET /tasks` |
| `evaluateTask(task_goal, checklist)` | `POST /evaluate` |
| `getNotionStatus()` / `disconnectNotion()` | Notion connection management |
| `getGithubStatus()` / `setGithubRepo()` / `disconnectGithub()` / `getGithubRepos()` | GitHub connection management |
| `getGoogleStatus()` / `disconnectGoogle()` | Google connection management |
| `getWorkspaces()` / `createWorkspace()` / `activateWorkspace()` / `deleteWorkspace()` | Workspace CRUD |

### `src/App.jsx`

Root component. Renders the header, tab navigation (Chat, Briefing, Schedules, Config), and the `BackendStatus` connection indicator.

### `src/components/ChatInterface.jsx`

Main chat panel. Consumes `streamChat()` to stream responses. Renders the live checklist, markdown response, draft action previews, and source citations.

### `src/components/MorningBriefing.jsx`

Displays the latest briefing fetched via `getLatestBriefing()`. Shows the compiled summary with dot-coded status indicators.

### `src/components/ScheduleManager.jsx`

Lists active scheduled jobs and allows adding new ones with a cron expression and worker type selector.

### `src/components/TaskChecklist.jsx`

Reusable component that renders a checklist with step progress indicators (pending / in_progress / done / skipped).

### `src/components/Config.jsx`

Configuration panel with three sections:
- **Integrations** — OAuth connect/disconnect buttons for GitHub, Notion, Google (Gmail + Calendar); Slack and Confluence show env-var status
- **Workspaces** — Add, activate, and delete workspace paths for the coding worker
- **Schedules** (embedded via ScheduleManager)

---

## Data Contracts

These shapes are fixed — field names must never change.

### TaskDefinition
```python
@dataclass
class ChecklistItem:
    id: str      # snake_case step id, e.g. "search_codebase"
    label: str   # human label, e.g. "Search codebase for context"
    status: str  # "pending" | "in_progress" | "done" | "skipped"

@dataclass
class TaskDefinition:
    intent: str              # "coding" | "docs" | "search" | "comms" | "briefing"
    task_goal: str           # one actionable sentence
    context: str             # extra context from the message
    checklist: list[ChecklistItem]
    sources: list[str]       # explicit sources mentioned: ["gmail", "github", ...]
```

### WorkerResult
```python
@dataclass
class WorkerResult:
    summary: str                          # main markdown answer for the user
    checklist_progress: list[ChecklistItem]  # updated checklist with final statuses
    raw_sources: list[dict]               # [{source, title, url, snippet}]
    draft_actions: list[dict]             # [{type, platform, body, ...}]
    error: str | None                     # None on success
```

---

## SSE Event Protocol

Every `/chat` response is a Server-Sent Event stream. Events are emitted in this order:

| Event | Payload | Description |
|---|---|---|
| `status` | `{ phase, message }` | Classification started |
| `task_definition` | `{ db_id, intent, task_goal, context, sources, checklist[] }` | Full parsed task |
| `checklist` | `{ id, label, status }` | One step update (emitted multiple times) |
| `text` | `{ content }` | Markdown response chunk |
| `result` | `{ summary, checklist_progress[], raw_sources[], draft_actions[], error }` | Terminal result |
| `error` | `{ message }` | On failure |
| `done` | `{}` | Always emitted last |
