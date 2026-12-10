"""速率与并发限制（附录 B6.3 / PRD G2）。

两级防线，都是进程内的，不引 Redis：

1. **按学生的滑动窗口**：每分钟 / 每小时各一个上限。单机 40 人的教室量级，
   一个 ``dict`` 足够；多 worker 部署会各算各的，但本项目本来就要求单 worker。
2. **全局并发信号量**：限制同时在飞的 LLM 调用数，避免 40 人同时开跑把
   上游配额瞬间打满。等不到槽位就快速失败，而不是无限排队。

限流命中**不调模型、不落库**——这一轮视为未发生，学生可以稍后重发。
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from weakref import WeakKeyDictionary

from app.config import Settings

MINUTE = 60.0
HOUR = 3600.0


class SlotBusy(Exception):
    """等不到全局 LLM 槽位。"""


# student_id -> 该生最近一小时内的请求时间戳（升序）
_hits: dict[int, deque[float]] = {}

# asyncio.Semaphore 绑定事件循环，测试里每个用例可能在不同 loop 上跑
_semaphores: WeakKeyDictionary[object, asyncio.Semaphore] = WeakKeyDictionary()


def reset() -> None:
    """测试清空窗口计数。"""
    _hits.clear()


def check(student_id: int, settings: Settings, *, now: float | None = None) -> str | None:
    """返回限流原因（``minute`` / ``hour``）；未超限返回 None。

    命中时不记录本次时间戳：被拒的请求不该继续占用配额，
    否则学生越重试，解锁时间越往后推。
    """
    if not settings.rate_limit_enabled:
        return None

    now = time.monotonic() if now is None else now
    window = _hits.setdefault(student_id, deque())

    # 超出小时窗口的记录一定也超出了分钟窗口，一次清理即可
    while window and now - window[0] > HOUR:
        window.popleft()

    in_minute = sum(1 for ts in window if now - ts <= MINUTE)
    if in_minute >= settings.rate_limit_per_min:
        return "minute"
    if len(window) >= settings.rate_limit_per_hour:
        return "hour"

    window.append(now)
    return None


def _semaphore(limit: int) -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = _semaphores.get(loop)
    if sem is None or getattr(sem, "_ta_limit", None) != limit:
        sem = asyncio.Semaphore(limit)
        sem._ta_limit = limit  # type: ignore[attr-defined]
        _semaphores[loop] = sem
    return sem


@asynccontextmanager
async def llm_slot(settings: Settings) -> AsyncIterator[None]:
    """占用一个全局 LLM 槽位；超时抛 ``SlotBusy``。"""
    if settings.llm_max_concurrency <= 0:
        yield
        return
    sem = _semaphore(settings.llm_max_concurrency)
    try:
        async with asyncio.timeout(settings.llm_slot_timeout):
            await sem.acquire()
    except TimeoutError as exc:
        raise SlotBusy() from exc
    try:
        yield
    finally:
        sem.release()
