import logging
import os
import urllib.parse
from contextlib import asynccontextmanager
from typing import Annotated

import httpx
from dotenv import load_dotenv
from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import BaseModel
from sqlmodel import Session, select

from backend.database import create_db_tables, get_session
from backend.models import BriefingResult, GithubConfig, GoogleConfig, NotionConfig, ScheduledJob, TaskHistory, Workspace
from backend.orchestrator import evaluate_task, orchestrate
from backend.scheduler import get_runnable_job, register_job, start_scheduler, stop_scheduler, unregister_job

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

SessionDep = Annotated[Session, Depends(get_session)]


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("AI Workspace OS starting up")
    create_db_tables()
    start_scheduler()
    yield
    logger.info("AI Workspace OS shutting down")
    stop_scheduler()


# ---------------------------------------------------------------------------
# App + CORS
# ---------------------------------------------------------------------------

app = FastAPI(title="AI Workspace OS", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[os.getenv("FRONTEND_URL", "http://localhost:5173")],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Request / Response models
# ---------------------------------------------------------------------------

class ChatRequest(BaseModel):
    message: str


class EvaluateRequest(BaseModel):
    task_goal: str
    checklist: list[dict]


class EvaluateResponse(BaseModel):
    evaluated: bool
    passed: list[str]
    failed: list[str]


class ScheduleRequest(BaseModel):
    cron_expr: str
    worker_type: str
    custom_goal: str | None = None


class ScheduleResponse(BaseModel):
    job_id: int
    cron_expr: str
    worker_type: str
    custom_goal: str | None
    is_active: bool
    created_at: str
    last_run_at: str | None
    last_run_status: str | None
    last_run_summary: str | None


class ScheduleListResponse(BaseModel):
    jobs: list[ScheduleResponse]


class TaskSummary(BaseModel):
    id: int
    intent: str
    task_goal: str
    created_at: str
    status: str


class TaskListResponse(BaseModel):
    tasks: list[TaskSummary]


class BriefingResponse(BaseModel):
    id: int | None
    summary: str | None
    created_at: str | None


class WorkspaceRequest(BaseModel):
    name: str
    path: str
    description: str | None = None


class WorkspaceResponse(BaseModel):
    id: int
    name: str
    path: str
    description: str | None
    is_active: bool
    created_at: str


class WorkspaceListResponse(BaseModel):
    workspaces: list[WorkspaceResponse]


class GithubStatusResponse(BaseModel):
    connected: bool
    login: str | None
    avatar_url: str | None
    repo_owner: str | None
    repo_name: str | None


class GithubRepoRequest(BaseModel):
    repo_owner: str
    repo_name: str


class NotionStatusResponse(BaseModel):
    connected: bool
    workspace_name: str | None
    workspace_icon: str | None
    owner_name: str | None


class GoogleStatusResponse(BaseModel):
    connected: bool
    user_email: str | None
    user_name: str | None
    user_picture: str | None
    scopes: str | None


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Orchestrator router  — /chat, /evaluate
# ---------------------------------------------------------------------------

orchestrator_router = APIRouter(tags=["orchestrator"])


@orchestrator_router.post("/chat")
async def chat(request: ChatRequest, session: SessionDep) -> StreamingResponse:
    logger.info("POST /chat message=%r", request.message[:80])
    return StreamingResponse(
        orchestrate(request.message, session),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@orchestrator_router.post("/evaluate")
async def evaluate(request: EvaluateRequest) -> EvaluateResponse:
    logger.info("POST /evaluate task_goal=%r", request.task_goal[:80])
    result = await evaluate_task(request.task_goal, request.checklist)
    return EvaluateResponse(
        evaluated=result["evaluated"],
        passed=result["passed"],
        failed=result["failed"],
    )


# ---------------------------------------------------------------------------
# Briefing router  — /briefing/latest
# ---------------------------------------------------------------------------

briefing_router = APIRouter(tags=["briefing"])


@briefing_router.get("/briefing/latest")
async def get_latest_briefing(session: SessionDep) -> BriefingResponse:
    result = session.exec(
        select(BriefingResult).order_by(BriefingResult.created_at.desc())
    ).first()
    if result is None:
        return BriefingResponse(id=None, summary=None, created_at=None)
    return BriefingResponse(
        id=result.id,
        summary=result.summary,
        created_at=result.created_at.isoformat(),
    )


# ---------------------------------------------------------------------------
# Scheduler router  — /schedule
# ---------------------------------------------------------------------------

scheduler_router = APIRouter(tags=["scheduler"])


def _job_to_response(j: ScheduledJob) -> ScheduleResponse:
    return ScheduleResponse(
        job_id=j.id,
        cron_expr=j.cron_expr,
        worker_type=j.worker_type,
        custom_goal=j.custom_goal,
        is_active=j.is_active,
        created_at=j.created_at.isoformat(),
        last_run_at=j.last_run_at.isoformat() if j.last_run_at else None,
        last_run_status=j.last_run_status,
        last_run_summary=j.last_run_summary,
    )


@scheduler_router.post("/schedule")
async def add_schedule(request: ScheduleRequest, session: SessionDep) -> ScheduleResponse:
    logger.info("POST /schedule cron=%r worker=%r", request.cron_expr, request.worker_type)
    job = ScheduledJob(
        cron_expr=request.cron_expr,
        worker_type=request.worker_type,
        custom_goal=request.custom_goal or None,
    )
    session.add(job)
    session.commit()
    session.refresh(job)
    register_job(job)
    return _job_to_response(job)


@scheduler_router.get("/schedule")
async def list_schedules(session: SessionDep) -> ScheduleListResponse:
    jobs = session.exec(select(ScheduledJob).where(ScheduledJob.is_active == True)).all()
    return ScheduleListResponse(jobs=[_job_to_response(j) for j in jobs])


@scheduler_router.delete("/schedule/{job_id}")
async def delete_schedule(job_id: int, session: SessionDep) -> dict:
    logger.info("DELETE /schedule/%d", job_id)
    job = session.get(ScheduledJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found")
    job.is_active = False
    session.add(job)
    session.commit()
    unregister_job(job_id)
    return {"deleted": job_id}


@scheduler_router.post("/schedule/{job_id}/run")
async def run_schedule_now(
    job_id: int,
    session: SessionDep,
    background_tasks: BackgroundTasks,
) -> dict:
    """
    Trigger a scheduled job immediately in the background.
    The cron schedule is not affected — the next cron tick still fires normally.
    Returns immediately with {"status": "started"} while the job runs asynchronously.
    """
    logger.info("POST /schedule/%d/run", job_id)
    job = session.get(ScheduledJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job {job_id} not found")
    if not job.is_active:
        raise HTTPException(status_code=400, detail="Job is inactive — reactivate it first")
    func = get_runnable_job(job)
    background_tasks.add_task(func)
    return {"status": "started", "job_id": job_id, "worker_type": job.worker_type}


# ---------------------------------------------------------------------------
# Tasks router  — /tasks
# ---------------------------------------------------------------------------

tasks_router = APIRouter(tags=["tasks"])


@tasks_router.get("/tasks")
async def list_tasks(session: SessionDep) -> TaskListResponse:
    rows = session.exec(
        select(TaskHistory).order_by(TaskHistory.created_at.desc()).limit(50)
    ).all()
    return TaskListResponse(
        tasks=[
            TaskSummary(
                id=t.id,
                intent=t.intent,
                task_goal=t.task_goal,
                created_at=t.created_at.isoformat(),
                status=t.status,
            )
            for t in rows
        ]
    )


# ---------------------------------------------------------------------------
# Workspace router  — /workspace
# ---------------------------------------------------------------------------

workspace_router = APIRouter(tags=["workspace"])


@workspace_router.get("/workspace")
async def list_workspaces(session: SessionDep) -> WorkspaceListResponse:
    rows = session.exec(select(Workspace).order_by(Workspace.created_at.desc())).all()
    return WorkspaceListResponse(
        workspaces=[
            WorkspaceResponse(
                id=w.id,
                name=w.name,
                path=w.path,
                description=w.description,
                is_active=w.is_active,
                created_at=w.created_at.isoformat(),
            )
            for w in rows
        ]
    )


@workspace_router.post("/workspace")
async def create_workspace(request: WorkspaceRequest, session: SessionDep) -> WorkspaceResponse:
    logger.info("POST /workspace name=%r path=%r", request.name, request.path)
    ws = Workspace(name=request.name, path=request.path, description=request.description)
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return WorkspaceResponse(
        id=ws.id,
        name=ws.name,
        path=ws.path,
        description=ws.description,
        is_active=ws.is_active,
        created_at=ws.created_at.isoformat(),
    )


@workspace_router.post("/workspace/{workspace_id}/activate")
async def activate_workspace(workspace_id: int, session: SessionDep) -> WorkspaceResponse:
    logger.info("POST /workspace/%d/activate", workspace_id)
    ws = session.get(Workspace, workspace_id)
    if ws is None:
        raise HTTPException(status_code=404, detail=f"Workspace {workspace_id} not found")
    # Deactivate all, then activate the target
    all_ws = session.exec(select(Workspace)).all()
    for w in all_ws:
        w.is_active = False
        session.add(w)
    ws.is_active = True
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return WorkspaceResponse(
        id=ws.id,
        name=ws.name,
        path=ws.path,
        description=ws.description,
        is_active=ws.is_active,
        created_at=ws.created_at.isoformat(),
    )


@workspace_router.delete("/workspace/{workspace_id}")
async def delete_workspace(workspace_id: int, session: SessionDep) -> dict:
    logger.info("DELETE /workspace/%d", workspace_id)
    ws = session.get(Workspace, workspace_id)
    if ws is None:
        raise HTTPException(status_code=404, detail=f"Workspace {workspace_id} not found")
    session.delete(ws)
    session.commit()
    return {"deleted": workspace_id}


@workspace_router.get("/workspace/browse")
async def browse_workspace_folder() -> dict:
    """
    Open a native macOS folder-picker dialog and return the selected path.
    Only works when the backend is running locally on macOS.
    """
    import asyncio

    proc = await asyncio.create_subprocess_exec(
        "osascript",
        "-e",
        'POSIX path of (choose folder with prompt "Select workspace folder")',
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, _ = await proc.communicate()

    if proc.returncode != 0:
        raise HTTPException(status_code=400, detail="cancelled")

    path = stdout.decode().strip().rstrip("/")
    logger.info("browse_workspace_folder: selected path=%r", path)
    return {"path": path}


# ---------------------------------------------------------------------------
# GitHub OAuth router  — /auth/github
# ---------------------------------------------------------------------------

_GITHUB_CLIENT_ID = os.getenv("GITHUB_CLIENT_ID", "")
_GITHUB_CLIENT_SECRET = os.getenv("GITHUB_CLIENT_SECRET", "")
_GITHUB_OAUTH_SCOPES = "repo read:user project"

github_router = APIRouter(tags=["github"])


def _get_github_config(session: Session) -> GithubConfig | None:
    return session.exec(select(GithubConfig)).first()


@github_router.get("/auth/github")
async def github_auth_start() -> RedirectResponse:
    """Redirect the browser to GitHub's OAuth authorization page."""
    if not _GITHUB_CLIENT_ID:
        raise HTTPException(status_code=500, detail="GITHUB_CLIENT_ID is not configured.")
    backend_url = os.getenv("BACKEND_URL", "http://localhost:8000")
    params = urllib.parse.urlencode({
        "client_id": _GITHUB_CLIENT_ID,
        "scope": _GITHUB_OAUTH_SCOPES,
        "redirect_uri": f"{backend_url}/auth/github/callback",
    })
    return RedirectResponse(f"https://github.com/login/oauth/authorize?{params}")


@github_router.get("/auth/github/callback")
async def github_auth_callback(
    code: str,
    session: SessionDep,
    error: str | None = None,
    error_description: str | None = None,
) -> RedirectResponse:
    """Exchange OAuth code for an access token, persist it, and redirect to frontend."""
    frontend_url = os.getenv("FRONTEND_URL", "http://localhost:5173")

    if error:
        logger.warning("GitHub OAuth error: %s — %s", error, error_description)
        return RedirectResponse(f"{frontend_url}/config?github=error&reason={urllib.parse.quote(error_description or error)}")

    if not _GITHUB_CLIENT_ID or not _GITHUB_CLIENT_SECRET:
        return RedirectResponse(f"{frontend_url}/config?github=error&reason=credentials+not+configured")

    # Exchange code → access token
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            token_resp = await client.post(
                "https://github.com/login/oauth/access_token",
                headers={"Accept": "application/json"},
                json={
                    "client_id": _GITHUB_CLIENT_ID,
                    "client_secret": _GITHUB_CLIENT_SECRET,
                    "code": code,
                },
            )
            token_resp.raise_for_status()
            token_data = token_resp.json()
    except Exception as exc:
        logger.error("GitHub token exchange failed: %s", exc)
        return RedirectResponse(f"{frontend_url}/config?github=error&reason=token+exchange+failed")

    access_token = token_data.get("access_token", "")
    if not access_token:
        reason = token_data.get("error_description", token_data.get("error", "no token returned"))
        return RedirectResponse(f"{frontend_url}/config?github=error&reason={urllib.parse.quote(reason)}")

    # Fetch the authenticated user's profile
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            user_resp = await client.get(
                "https://api.github.com/user",
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/vnd.github+json",
                },
            )
            user_resp.raise_for_status()
            user_data = user_resp.json()
    except Exception as exc:
        logger.error("GitHub user fetch failed: %s", exc)
        user_data = {}

    # Upsert GithubConfig — only one row, ever
    existing = _get_github_config(session)
    if existing:
        existing.access_token = access_token
        existing.token_type = token_data.get("token_type", "bearer")
        existing.scope = token_data.get("scope", "")
        existing.github_login = user_data.get("login", "")
        existing.github_avatar_url = user_data.get("avatar_url", "")
        session.add(existing)
    else:
        config = GithubConfig(
            access_token=access_token,
            token_type=token_data.get("token_type", "bearer"),
            scope=token_data.get("scope", ""),
            github_login=user_data.get("login", ""),
            github_avatar_url=user_data.get("avatar_url", ""),
        )
        session.add(config)
    session.commit()

    logger.info("GitHub OAuth connected: login=%s", user_data.get("login", "unknown"))
    return RedirectResponse(f"{frontend_url}/config?github=connected")


@github_router.get("/auth/github/status")
async def github_status(session: SessionDep) -> GithubStatusResponse:
    config = _get_github_config(session)
    if config is None:
        return GithubStatusResponse(connected=False, login=None, avatar_url=None, repo_owner=None, repo_name=None)
    return GithubStatusResponse(
        connected=True,
        login=config.github_login or None,
        avatar_url=config.github_avatar_url or None,
        repo_owner=config.repo_owner or None,
        repo_name=config.repo_name or None,
    )


@github_router.post("/auth/github/repo")
async def set_github_repo(request: GithubRepoRequest, session: SessionDep) -> GithubStatusResponse:
    logger.info("POST /auth/github/repo owner=%r repo=%r", request.repo_owner, request.repo_name)
    config = _get_github_config(session)
    if config is None:
        raise HTTPException(status_code=400, detail="GitHub is not connected — complete OAuth first.")
    config.repo_owner = request.repo_owner.strip()
    config.repo_name = request.repo_name.strip()
    session.add(config)
    session.commit()
    session.refresh(config)
    return GithubStatusResponse(
        connected=True,
        login=config.github_login or None,
        avatar_url=config.github_avatar_url or None,
        repo_owner=config.repo_owner or None,
        repo_name=config.repo_name or None,
    )


@github_router.get("/auth/github/repos")
async def list_github_repos(session: SessionDep) -> dict:
    """Fetch the authenticated user's repositories from GitHub."""
    config = _get_github_config(session)
    if config is None or not config.access_token:
        raise HTTPException(status_code=401, detail="GitHub not connected.")

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.get(
                "https://api.github.com/user/repos",
                headers={
                    "Authorization": f"Bearer {config.access_token}",
                    "Accept": "application/vnd.github+json",
                },
                params={"sort": "updated", "per_page": 100, "type": "all"},
            )
            resp.raise_for_status()
            raw = resp.json()
    except httpx.HTTPStatusError as exc:
        logger.error("list_github_repos HTTP error: %s", exc)
        raise HTTPException(status_code=502, detail=f"GitHub API error: {exc.response.status_code}")
    except Exception as exc:
        logger.error("list_github_repos error: %s", exc)
        raise HTTPException(status_code=502, detail="Could not reach GitHub API.")

    repos = [
        {
            "full_name": r["full_name"],
            "name": r["name"],
            "owner": r["owner"]["login"],
            "description": r.get("description") or "",
            "private": r["private"],
            "language": r.get("language") or "",
            "stars": r.get("stargazers_count", 0),
            "updated_at": r.get("updated_at", ""),
        }
        for r in raw
    ]
    return {"repos": repos}


@github_router.delete("/auth/github")
async def github_disconnect(session: SessionDep) -> dict:
    config = _get_github_config(session)
    if config:
        session.delete(config)
        session.commit()
        logger.info("GitHub disconnected")
    return {"disconnected": True}


# ---------------------------------------------------------------------------
# Notion OAuth router  — /auth/notion
# ---------------------------------------------------------------------------

_NOTION_CLIENT_ID = os.getenv("NOTION_CLIENT_ID", "")
_NOTION_CLIENT_SECRET = os.getenv("NOTION_CLIENT_SECRET", "")
_NOTION_TOKEN_URL = "https://api.notion.com/v1/oauth/token"
_NOTION_AUTH_URL = "https://api.notion.com/v1/oauth/authorize"

notion_router = APIRouter(tags=["notion"])


def _get_notion_config(session: Session) -> NotionConfig | None:
    return session.exec(select(NotionConfig)).first()


@notion_router.get("/auth/notion")
async def notion_auth_start() -> RedirectResponse:
    """Redirect the browser to Notion's OAuth authorization page."""
    if not _NOTION_CLIENT_ID:
        raise HTTPException(status_code=500, detail="NOTION_CLIENT_ID is not configured.")
    backend_url = os.getenv("BACKEND_URL", "http://localhost:8000")
    params = urllib.parse.urlencode({
        "client_id": _NOTION_CLIENT_ID,
        "response_type": "code",
        "owner": "user",
        "redirect_uri": f"{backend_url}/auth/notion/callback",
    })
    return RedirectResponse(f"{_NOTION_AUTH_URL}?{params}")


@notion_router.get("/auth/notion/callback")
async def notion_auth_callback(
    session: SessionDep,
    code: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    """Exchange OAuth code for a Notion access token and redirect to the frontend."""
    import base64

    frontend_url = os.getenv("FRONTEND_URL", "http://localhost:5173")

    if error or not code:
        reason = error or "no code returned"
        logger.warning("Notion OAuth error: %s", reason)
        return RedirectResponse(
            f"{frontend_url}/config?notion=error&reason={urllib.parse.quote(reason)}"
        )

    if not _NOTION_CLIENT_ID or not _NOTION_CLIENT_SECRET:
        return RedirectResponse(
            f"{frontend_url}/config?notion=error&reason=credentials+not+configured"
        )

    backend_url = os.getenv("BACKEND_URL", "http://localhost:8000")
    redirect_uri = f"{backend_url}/auth/notion/callback"

    # Notion requires HTTP Basic auth for the token exchange
    credentials = base64.b64encode(
        f"{_NOTION_CLIENT_ID}:{_NOTION_CLIENT_SECRET}".encode()
    ).decode()

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            token_resp = await client.post(
                _NOTION_TOKEN_URL,
                headers={
                    "Authorization": f"Basic {credentials}",
                    "Content-Type": "application/json",
                },
                json={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                },
            )
            token_resp.raise_for_status()
            token_data = token_resp.json()
    except Exception as exc:
        logger.error("Notion token exchange failed: %s", exc)
        return RedirectResponse(
            f"{frontend_url}/config?notion=error&reason=token+exchange+failed"
        )

    access_token = token_data.get("access_token", "")
    if not access_token:
        reason = token_data.get("error", "no token returned")
        return RedirectResponse(
            f"{frontend_url}/config?notion=error&reason={urllib.parse.quote(reason)}"
        )

    # Extract workspace + owner info from the token response
    owner_obj = token_data.get("owner", {})
    owner_user = owner_obj.get("user", {}) if isinstance(owner_obj, dict) else {}
    owner_name = owner_user.get("name", "") or owner_obj.get("workspace", {}).get("name", "")

    workspace_icon_raw = token_data.get("workspace_icon")
    workspace_icon: str | None = None
    if isinstance(workspace_icon_raw, dict):
        workspace_icon = workspace_icon_raw.get("emoji") or workspace_icon_raw.get("external", {}).get("url")
    elif isinstance(workspace_icon_raw, str):
        workspace_icon = workspace_icon_raw

    # Upsert — only one Notion connection at a time
    existing = _get_notion_config(session)
    if existing:
        existing.access_token = access_token
        existing.workspace_id = token_data.get("workspace_id", "")
        existing.workspace_name = token_data.get("workspace_name", "")
        existing.workspace_icon = workspace_icon
        existing.bot_id = token_data.get("bot_id", "")
        existing.owner_name = owner_name
        session.add(existing)
    else:
        config = NotionConfig(
            access_token=access_token,
            workspace_id=token_data.get("workspace_id", ""),
            workspace_name=token_data.get("workspace_name", ""),
            workspace_icon=workspace_icon,
            bot_id=token_data.get("bot_id", ""),
            owner_name=owner_name,
        )
        session.add(config)
    session.commit()

    logger.info(
        "Notion OAuth connected: workspace=%s owner=%s",
        token_data.get("workspace_name"), owner_name,
    )
    return RedirectResponse(f"{frontend_url}/config?notion=connected")


@notion_router.get("/auth/notion/status")
async def notion_status(session: SessionDep) -> NotionStatusResponse:
    config = _get_notion_config(session)
    if config is None:
        return NotionStatusResponse(
            connected=False,
            workspace_name=None,
            workspace_icon=None,
            owner_name=None,
        )
    return NotionStatusResponse(
        connected=True,
        workspace_name=config.workspace_name or None,
        workspace_icon=config.workspace_icon or None,
        owner_name=config.owner_name or None,
    )


@notion_router.delete("/auth/notion")
async def notion_disconnect(session: SessionDep) -> dict:
    config = _get_notion_config(session)
    if config:
        session.delete(config)
        session.commit()
        logger.info("Notion disconnected")
    return {"disconnected": True}


# ---------------------------------------------------------------------------
# Google OAuth router  — /auth/google
# ---------------------------------------------------------------------------

# Reads GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET; falls back to GMAIL_ variants
# so the existing .env credentials work without modification.
_GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID") or os.getenv("GMAIL_CLIENT_ID", "")
_GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET") or os.getenv("GMAIL_CLIENT_SECRET", "")
_GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
_GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v3/userinfo"
_GOOGLE_SCOPES = " ".join([
    "openid",
    "email",
    "profile",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/calendar.readonly",
])

google_router = APIRouter(tags=["google"])


def _get_google_config(session: Session) -> GoogleConfig | None:
    return session.exec(select(GoogleConfig)).first()


@google_router.get("/auth/google")
async def google_auth_start() -> RedirectResponse:
    """Redirect the browser to Google's OAuth authorization page."""
    if not _GOOGLE_CLIENT_ID:
        raise HTTPException(status_code=500, detail="GOOGLE_CLIENT_ID (or GMAIL_CLIENT_ID) is not configured.")
    backend_url = os.getenv("BACKEND_URL", "http://localhost:8000")
    params = urllib.parse.urlencode({
        "client_id": _GOOGLE_CLIENT_ID,
        "redirect_uri": f"{backend_url}/auth/google/callback",
        "response_type": "code",
        "scope": _GOOGLE_SCOPES,
        "access_type": "offline",   # request a refresh token
        "prompt": "consent",        # always show consent to guarantee refresh_token is returned
    })
    return RedirectResponse(f"{_GOOGLE_AUTH_URL}?{params}")


@google_router.get("/auth/google/callback")
async def google_auth_callback(
    session: SessionDep,
    code: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
) -> RedirectResponse:
    """Exchange OAuth code for Google tokens, persist them, and redirect to frontend."""
    from datetime import datetime, timedelta

    frontend_url = os.getenv("FRONTEND_URL", "http://localhost:5173")

    if error or not code:
        reason = error_description or error or "no code returned"
        logger.warning("Google OAuth error: %s", reason)
        return RedirectResponse(
            f"{frontend_url}/config?google=error&reason={urllib.parse.quote(reason)}"
        )

    if not _GOOGLE_CLIENT_ID or not _GOOGLE_CLIENT_SECRET:
        return RedirectResponse(
            f"{frontend_url}/config?google=error&reason=credentials+not+configured"
        )

    backend_url = os.getenv("BACKEND_URL", "http://localhost:8000")
    redirect_uri = f"{backend_url}/auth/google/callback"

    # Exchange code → tokens
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            token_resp = await client.post(
                _GOOGLE_TOKEN_URL,
                data={
                    "client_id": _GOOGLE_CLIENT_ID,
                    "client_secret": _GOOGLE_CLIENT_SECRET,
                    "code": code,
                    "grant_type": "authorization_code",
                    "redirect_uri": redirect_uri,
                },
            )
            token_resp.raise_for_status()
            token_data = token_resp.json()
    except Exception as exc:
        logger.error("Google token exchange failed: %s", exc)
        return RedirectResponse(
            f"{frontend_url}/config?google=error&reason=token+exchange+failed"
        )

    access_token = token_data.get("access_token", "")
    refresh_token = token_data.get("refresh_token", "")
    if not access_token:
        reason = token_data.get("error_description", token_data.get("error", "no token returned"))
        return RedirectResponse(
            f"{frontend_url}/config?google=error&reason={urllib.parse.quote(reason)}"
        )

    expires_in = token_data.get("expires_in", 3600)
    token_expiry = datetime.utcnow() + timedelta(seconds=expires_in - 60)

    # Fetch the authenticated user's profile
    user_data: dict = {}
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            user_resp = await client.get(
                _GOOGLE_USERINFO_URL,
                headers={"Authorization": f"Bearer {access_token}"},
            )
            user_resp.raise_for_status()
            user_data = user_resp.json()
    except Exception as exc:
        logger.warning("Google userinfo fetch failed: %s", exc)

    # Upsert GoogleConfig — only one row, ever
    existing = _get_google_config(session)
    if existing:
        existing.access_token = access_token
        if refresh_token:  # Google only returns refresh_token on first consent
            existing.refresh_token = refresh_token
        existing.token_expiry = token_expiry
        existing.user_email = user_data.get("email", "")
        existing.user_name = user_data.get("name", "")
        existing.user_picture = user_data.get("picture")
        existing.scopes = token_data.get("scope", "")
        session.add(existing)
    else:
        config = GoogleConfig(
            access_token=access_token,
            refresh_token=refresh_token,
            token_expiry=token_expiry,
            user_email=user_data.get("email", ""),
            user_name=user_data.get("name", ""),
            user_picture=user_data.get("picture"),
            scopes=token_data.get("scope", ""),
        )
        session.add(config)
    session.commit()

    logger.info("Google OAuth connected: email=%s", user_data.get("email", "unknown"))
    return RedirectResponse(f"{frontend_url}/config?google=connected")


@google_router.get("/auth/google/status")
async def google_status(session: SessionDep) -> GoogleStatusResponse:
    config = _get_google_config(session)
    if config is None:
        return GoogleStatusResponse(
            connected=False,
            user_email=None,
            user_name=None,
            user_picture=None,
            scopes=None,
        )
    return GoogleStatusResponse(
        connected=True,
        user_email=config.user_email or None,
        user_name=config.user_name or None,
        user_picture=config.user_picture or None,
        scopes=config.scopes or None,
    )


@google_router.delete("/auth/google")
async def google_disconnect(session: SessionDep) -> dict:
    config = _get_google_config(session)
    if config:
        session.delete(config)
        session.commit()
        logger.info("Google disconnected")
    return {"disconnected": True}


# ---------------------------------------------------------------------------
# Register routers
# ---------------------------------------------------------------------------

app.include_router(orchestrator_router)
app.include_router(briefing_router)
app.include_router(scheduler_router)
app.include_router(tasks_router)
app.include_router(workspace_router)
app.include_router(github_router)
app.include_router(notion_router)
app.include_router(google_router)
