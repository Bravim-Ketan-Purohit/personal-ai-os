from datetime import datetime
from typing import Optional

from sqlmodel import Field, SQLModel


class ScheduledJob(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    cron_expr: str
    worker_type: str  # coding | docs | search | comms | briefing
    custom_goal: Optional[str] = Field(default=None)   # user-defined prompt; falls back to _DEFAULT_GOALS
    is_active: bool = Field(default=True)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    last_run_at: Optional[datetime] = Field(default=None)
    last_run_status: Optional[str] = Field(default=None)   # "success" | "error"
    last_run_summary: Optional[str] = Field(default=None)  # first 500 chars of result


class BriefingResult(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    summary: str
    raw_json: Optional[str] = Field(default=None)  # serialised WorkerResult
    created_at: datetime = Field(default_factory=datetime.utcnow)


class TaskHistory(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    intent: str  # coding | docs | search | comms | briefing
    task_goal: str
    context: str = Field(default="")
    status: str = Field(default="pending")  # pending | in_progress | done | error
    created_at: datetime = Field(default_factory=datetime.utcnow)
    completed_at: Optional[datetime] = Field(default=None)
    result_summary: Optional[str] = Field(default=None)
    error: Optional[str] = Field(default=None)


class Workspace(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str
    path: str                               # absolute or ~ path to the target codebase
    description: Optional[str] = Field(default=None)
    is_active: bool = Field(default=False)  # only one workspace is active at a time
    created_at: datetime = Field(default_factory=datetime.utcnow)


class GithubConfig(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    access_token: str
    token_type: str = Field(default="bearer")
    scope: str = Field(default="")
    github_login: str = Field(default="")   # GitHub username
    github_avatar_url: str = Field(default="")
    repo_owner: str = Field(default="")     # configured target repo owner
    repo_name: str = Field(default="")      # configured target repo name
    created_at: datetime = Field(default_factory=datetime.utcnow)


class NotionConfig(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    access_token: str                           # injected as NOTION_TOKEN to mcp subprocess
    workspace_id: str = Field(default="")
    workspace_name: str = Field(default="")
    workspace_icon: Optional[str] = Field(default=None)   # emoji or URL
    bot_id: str = Field(default="")
    owner_name: str = Field(default="")         # Notion user display name
    created_at: datetime = Field(default_factory=datetime.utcnow)


class GoogleConfig(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    access_token: str                               # short-lived; injected as GMAIL_ACCESS_TOKEN / GOOGLE_CALENDAR_ACCESS_TOKEN
    refresh_token: str = Field(default="")          # long-lived; used to refresh access_token
    token_expiry: Optional[datetime] = Field(default=None)   # naive UTC when access_token expires
    user_email: str = Field(default="")
    user_name: str = Field(default="")
    user_picture: Optional[str] = Field(default=None)
    scopes: str = Field(default="")
    created_at: datetime = Field(default_factory=datetime.utcnow)
