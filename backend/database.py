import logging
import os
from typing import Generator

from dotenv import load_dotenv
from sqlmodel import Session, SQLModel, create_engine

load_dotenv()

logger = logging.getLogger(__name__)

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./workspace_os.db")

# connect_args required for SQLite to work across threads (FastAPI uses a thread pool)
engine = create_engine(
    DATABASE_URL,
    echo=False,
    connect_args={"check_same_thread": False},
)


def create_db_tables() -> None:
    # Models must be imported before create_all so SQLModel registers their metadata
    import backend.models  # noqa: F401
    SQLModel.metadata.create_all(engine)
    _run_migrations()
    logger.info("Database tables created (or verified existing)")


def _run_migrations() -> None:
    """Add new columns to existing tables without dropping data (SQLite ALTER TABLE)."""
    from sqlalchemy import text
    new_cols = [
        ("scheduledjob", "custom_goal",      "ALTER TABLE scheduledjob ADD COLUMN custom_goal TEXT"),
        ("scheduledjob", "last_run_at",       "ALTER TABLE scheduledjob ADD COLUMN last_run_at DATETIME"),
        ("scheduledjob", "last_run_status",   "ALTER TABLE scheduledjob ADD COLUMN last_run_status VARCHAR"),
        ("scheduledjob", "last_run_summary",  "ALTER TABLE scheduledjob ADD COLUMN last_run_summary TEXT"),
    ]
    with engine.connect() as conn:
        for table, col, sql in new_cols:
            rows = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
            existing = {row[1] for row in rows}
            if col not in existing:
                conn.execute(text(sql))
                conn.commit()
                logger.info("Migration: added column %s.%s", table, col)


def get_session() -> Generator[Session, None, None]:
    with Session(engine) as session:
        yield session
