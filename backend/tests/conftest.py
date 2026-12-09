from __future__ import annotations

import os
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

import pytest


@pytest.fixture()
def tmp_db_url() -> str:
    tmp = tempfile.mkdtemp()
    return f"sqlite+aiosqlite:///{Path(tmp, 'test.db').as_posix()}"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch, tmp_db_url: str):
    monkeypatch.setenv("DATABASE_URL", tmp_db_url)
    monkeypatch.setenv("SESSION_SECRET", "test-secret")
    monkeypatch.setenv("MODEL_API_KEY", "test-key")


@pytest.fixture(autouse=True)
def _reset_teacher_password():
    """settings 是进程级单例，教师端测试改过口令后必须复位，
    否则本地 .env 里配了口令时会污染"未配置时关闭"这类测试。"""
    from app.config import get_settings

    get_settings().teacher_password = ""
    yield
    get_settings().teacher_password = ""


@pytest.fixture()
async def db(tmp_db_url: str) -> AsyncIterator[None]:
    """重建引擎并建表，每个测试独立的库。"""
    from app.db import session as db_session

    engine = db_session.create_engine(tmp_db_url)
    db_session.SessionFactory = db_session.async_sessionmaker(
        engine, class_=db_session.AsyncSession, expire_on_commit=False
    )
    from sqlmodel import SQLModel

    # 表模型必须先导入并注册到 metadata，否则单独运行某个测试时
    # create_all 看不到任何表，建库结果为空。
    import app.db.models  # noqa: F401
    from app.db.models import ChatSession, Message, Student  # noqa: F401

    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    yield
    await engine.dispose()
