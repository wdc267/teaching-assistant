from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import get_settings


def _ensure_sqlite_dir(url: str) -> None:
    if url.startswith("sqlite") and "///" in url:
        path = url.split("///", 1)[1]
        if path and path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)


def create_engine(url: str | None = None) -> AsyncEngine:
    url = url or get_settings().database_url
    _ensure_sqlite_dir(url)
    # 单进程单 worker，SQLite 足够；多进程会互相阻塞，PRD 13.3 已约束
    engine = create_async_engine(url, echo=False, pool_pre_ping=True)

    if url.startswith("sqlite"):

        @event.listens_for(engine.sync_engine, "connect")
        def _set_sqlite_pragma(dbapi_conn, _record):  # type: ignore[no-untyped-def]
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA busy_timeout=5000")
            cur.close()

    return engine


engine: AsyncEngine = create_engine()
SessionFactory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


# 增量列（B10）。create_all 只建新表、不改已有表，已有库必须补列，
# 否则升级后 SELECT 会报 "no such column"。全部可空，补列是纯增量操作。
_ADDED_COLUMNS: list[tuple[str, str, str]] = [
    ("sessions", "task", "VARCHAR(60)"),
    ("sessions", "task_card", "TEXT"),
    ("messages", "core_confusion", "VARCHAR(100)"),
    ("messages", "usage_json", "TEXT"),
    ("kb_books", "embedding_model", "VARCHAR(100)"),
]


def migrate_schema(conn) -> None:  # type: ignore[no-untyped-def]
    from sqlalchemy import text

    for table, column, ddl in _ADDED_COLUMNS:
        rows = conn.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
        existing = {row[1] for row in rows}
        if existing and column not in existing:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))


def ensure_kb_fts(conn) -> None:  # type: ignore[no-untyped-def]
    """建教材检索用的 FTS5 虚拟表（附录 B4.6）。

    SQLModel 的 ``create_all`` 不会建虚拟表，所以必须单独执行。
    表是独立 FTS 表，只存 ``chunk_id`` 与分词后的正文；入库脚本负责同步。
    """
    conn.exec_driver_sql(
        "CREATE VIRTUAL TABLE IF NOT EXISTS kb_chunks_fts "
        "USING fts5(chunk_id UNINDEXED, content_fts)"
    )


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
        if str(engine.url).startswith("sqlite"):
            await conn.run_sync(migrate_schema)
            await conn.run_sync(ensure_kb_fts)


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionFactory() as session:
        yield session
