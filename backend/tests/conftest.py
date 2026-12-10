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


@pytest.fixture(autouse=True)
def _reset_context_settings():
    """settings 是进程级单例，上下文压缩测试会临时调小预算，测完必须复位。"""
    from app.config import get_settings

    s = get_settings()
    saved = (
        s.context_char_budget,
        s.context_keep_min_messages,
        s.summary_min_new_messages,
    )
    yield
    (
        s.context_char_budget,
        s.context_keep_min_messages,
        s.summary_min_new_messages,
    ) = saved


@pytest.fixture(autouse=True)
def _reset_rate_limit():
    """限流是进程内全局状态，且默认启用。

    大多数用例按"一个学生连发很多轮"写，若不禁用会被自己触发 429。
    需要测限流的用例自行打开 ``rate_limit_enabled``。
    """
    from app.config import get_settings
    from app.services import ratelimit

    s = get_settings()
    saved = (
        s.rate_limit_enabled,
        s.rate_limit_per_min,
        s.rate_limit_per_hour,
        s.llm_max_concurrency,
    )
    s.rate_limit_enabled = False
    ratelimit.reset()
    yield
    (
        s.rate_limit_enabled,
        s.rate_limit_per_min,
        s.rate_limit_per_hour,
        s.llm_max_concurrency,
    ) = saved
    ratelimit.reset()


@pytest.fixture(autouse=True)
def _reset_input_filter():
    """本机 .env 可能配了学校敏感词表，测试默认清空。"""
    from app.config import get_settings

    s = get_settings()
    saved = s.input_blocked_terms
    s.input_blocked_terms = ""
    yield
    s.input_blocked_terms = saved


@pytest.fixture(autouse=True)
def _reset_runtime_limits():
    """生成上限与单轮超时也是全局单例，测完复位。"""
    from app.config import get_settings

    s = get_settings()
    saved = (s.gen_max_tokens, s.turn_timeout)
    yield
    s.gen_max_tokens, s.turn_timeout = saved


@pytest.fixture(autouse=True)
def _reset_embedding_settings():
    """settings 是进程级单例：清空本机 .env 里的 embedding 配置，
    避免测试调用真实 API；需要测试向量路径的用例自行 monkeypatch。"""
    from app.config import get_settings

    s = get_settings()
    saved = (s.embedding_base_url, s.embedding_api_key, s.embedding_model)
    s.embedding_base_url = ""
    s.embedding_api_key = ""
    s.embedding_model = ""
    yield
    s.embedding_base_url, s.embedding_api_key, s.embedding_model = saved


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
        # FTS5 虚拟表不在 metadata 里，测试库也要显式创建
        await conn.run_sync(db_session.ensure_kb_fts)
    yield
    await engine.dispose()
