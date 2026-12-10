"""附录 B6.3：速率限制与全局并发槽位。"""

from __future__ import annotations

import asyncio

import pytest

from app.config import get_settings
from app.services import ratelimit
from tests.test_api import FakeLLM, answer, make_client


@pytest.fixture(autouse=True)
def _clean_windows():
    ratelimit.reset()
    yield
    ratelimit.reset()


def _enable(per_min: int = 2, per_hour: int = 5) -> None:
    s = get_settings()
    s.rate_limit_enabled = True
    s.rate_limit_per_min = per_min
    s.rate_limit_per_hour = per_hour


# ---------- 纯函数窗口 ----------
def test_minute_window_blocks_and_recovers():
    _enable(per_min=2, per_hour=100)
    s = get_settings()
    assert ratelimit.check(1, s, now=0.0) is None
    assert ratelimit.check(1, s, now=1.0) is None
    assert ratelimit.check(1, s, now=2.0) == "minute"
    # 窗口滑出后可再发（第一次的 0s 已过期）
    assert ratelimit.check(1, s, now=61.0) is None


def test_hour_window_blocks():
    _enable(per_min=100, per_hour=3)
    s = get_settings()
    for t in (0.0, 100.0, 200.0):
        assert ratelimit.check(1, s, now=t) is None
    assert ratelimit.check(1, s, now=300.0) == "hour"
    # 一小时外的记录被清理，重新可发
    assert ratelimit.check(1, s, now=3700.0) is None


def test_rejected_request_does_not_consume_quota():
    _enable(per_min=1, per_hour=100)
    s = get_settings()
    assert ratelimit.check(1, s, now=0.0) is None
    assert ratelimit.check(1, s, now=1.0) == "minute"
    # 被拒的那次不应把 60s 窗口继续往后推
    assert ratelimit.check(1, s, now=61.0) is None


def test_students_have_separate_windows():
    _enable(per_min=1, per_hour=100)
    s = get_settings()
    assert ratelimit.check(1, s, now=0.0) is None
    assert ratelimit.check(1, s, now=1.0) == "minute"
    assert ratelimit.check(2, s, now=1.0) is None


def test_disabled_means_no_limit():
    s = get_settings()
    s.rate_limit_enabled = False
    for t in range(50):
        assert ratelimit.check(1, s, now=float(t)) is None


# ---------- 接入主链路 ----------
def test_rate_limited_turn_calls_no_model_and_persists_nothing(db):
    from app.db import repo
    from app.domain import constants as C

    _enable(per_min=1, per_hour=100)
    fake = FakeLLM(script=[answer("incorrect")], replies=["再想想。"])
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "限流生"}).json()["active_session_id"]

    with client.stream("POST", f"/api/sessions/{sid}/messages", json={"content": "第一问"}) as r:
        r.read()
    judge_after_first = fake.judge_calls

    with client.stream("POST", f"/api/sessions/{sid}/messages", json={"content": "第二问"}) as r:
        body = r.read().decode()

    assert C.TEXT_RATE_LIMITED in body
    assert "rate_limited" in body
    assert fake.judge_calls == judge_after_first  # 没有新增模型调用

    msgs = asyncio.run(repo.list_messages(sid))
    assert len(msgs) == 2  # 只有第一轮的两条


# ---------- 全局并发槽位 ----------
def test_llm_slot_times_out_when_full():
    s = get_settings()
    s.llm_max_concurrency = 1
    s.llm_slot_timeout = 0.05

    async def scenario() -> None:
        async with ratelimit.llm_slot(s):
            with pytest.raises(ratelimit.SlotBusy):
                async with ratelimit.llm_slot(s):
                    pass  # pragma: no cover

    asyncio.run(scenario())


def test_llm_slot_released_after_use():
    s = get_settings()
    s.llm_max_concurrency = 1
    s.llm_slot_timeout = 0.05

    async def scenario() -> None:
        async with ratelimit.llm_slot(s):
            pass
        async with ratelimit.llm_slot(s):
            pass

    asyncio.run(scenario())


def test_busy_turn_returns_fixed_text(db, monkeypatch):
    from app.domain import constants as C

    s = get_settings()
    s.llm_max_concurrency = 1
    s.llm_slot_timeout = 0.01

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def full(_settings):
        raise ratelimit.SlotBusy()
        yield  # pragma: no cover

    monkeypatch.setattr(ratelimit, "llm_slot", full)
    client = make_client(FakeLLM(script=[answer("incorrect")], replies=["再想想。"]))
    sid = client.post("/api/students/lookup", json={"name": "忙"}).json()["active_session_id"]

    with client.stream("POST", f"/api/sessions/{sid}/messages", json={"content": "你好"}) as r:
        body = r.read().decode()

    assert C.TEXT_BUSY in body
    assert "busy" in body
