from __future__ import annotations

import json
import logging
import re
import traceback
from datetime import datetime, timezone

from fastapi import APIRouter, Cookie, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sse_starlette.sse import EventSourceResponse

from app.api.deps import get_llm, read_student_id, sign_student_id
from app.api.schemas import (
    LookupIn,
    MessageOut,
    RecentTaskOut,
    SendIn,
    SessionDetailOut,
    SessionListOut,
    SessionOut,
    StudentOut,
    StudentOverviewOut,
)
from app.config import get_settings
from app.db import repo
from app.domain import constants as C
from app.services.chat_service import chat_stream

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api")
settings = get_settings()


def normalize_name(raw: str) -> str:
    """接受 "姓名张三" 或直接输入 "张三"，统一取出姓名部分。"""
    match = re.match(C.NAME_PATTERN, raw)
    return (match.group(1) if match else raw).strip()


def _require_student(token: str | None) -> int:
    student_id = read_student_id(token)
    if student_id is None:
        raise HTTPException(status_code=401, detail="need_name")
    return student_id


async def _audit(
    request: Request | None,
    *,
    student_id: int | None,
    action: str,
    target_type: str | None = None,
    target_id: str | None = None,
) -> None:
    """审计写入失败绝不影响请求本身（附录 B6.7）。"""
    try:
        await repo.add_audit(
            actor_type="student",
            actor_id=str(student_id) if student_id is not None else None,
            action=action,
            target_type=target_type,
            target_id=target_id,
            ip=request.client.host if request and request.client else None,
        )
    except Exception:  # noqa: BLE001
        logger.warning("audit write failed: action=%s", action, exc_info=True)


async def _owned_session(session_id: int, student_id: int):
    """取学生自己的、未被删除的会话。软删除后对学生等同于不存在。"""
    s = await repo.get_session(session_id)
    if s is None or s.student_id != student_id or s.deleted_at is not None:
        raise HTTPException(status_code=404, detail="session_not_found")
    return s


# ---------- 学生 ----------
@router.post("/students/lookup", response_model=StudentOut)
async def lookup_student(body: LookupIn, response: Response) -> StudentOut:
    name = normalize_name(body.name)
    student = await repo.get_or_create_student(name)
    active = await repo.latest_session(student.id)  # type: ignore[arg-type]
    if active is None:
        active = await repo.create_session(student.id, C.DEFAULT_SESSION_TITLE)  # type: ignore[arg-type]

    response.set_cookie(
        key=settings.cookie_name,
        value=sign_student_id(student.id),  # type: ignore[arg-type]
        max_age=settings.cookie_max_age,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return StudentOut(student_id=student.id, name=student.name, active_session_id=active.id)  # type: ignore[arg-type]


@router.get("/me", response_model=StudentOut)
async def me(ta_student: str | None = Cookie(default=None)) -> StudentOut:
    student_id = _require_student(ta_student)
    student = await repo.get_student(student_id)
    if student is None:
        raise HTTPException(status_code=401, detail="need_name")
    active = await repo.latest_session(student_id)
    return StudentOut(
        student_id=student_id,
        name=student.name,
        active_session_id=active.id if active else None,
    )


# ---------- 会话 ----------
@router.get("/sessions", response_model=SessionListOut)
async def list_sessions(
    cursor: str | None = None,
    limit: int = 20,
    ta_student: str | None = Cookie(default=None),
) -> SessionListOut:
    student_id = _require_student(ta_student)
    parsed = None
    if cursor:
        try:
            ts_str, sid_str = cursor.split(":", 1)
            parsed = (float(ts_str), int(sid_str))
        except ValueError:
            parsed = None

    rows = await repo.list_sessions(student_id, cursor=parsed, limit=min(limit, 50))
    items = [
        SessionOut(
            id=s.id,  # type: ignore[arg-type]
            title=s.title,
            created_at=s.created_at,
            updated_at=s.updated_at,
            message_count=n,
        )
        for s, n in rows
    ]
    next_cursor = None
    if items and len(items) == min(limit, 50):
        last = items[-1]
        ts = last.updated_at.timestamp()
        next_cursor = f"{ts}:{last.id}"
    return SessionListOut(items=items, next_cursor=next_cursor)


@router.post("/sessions", response_model=SessionOut)
async def create_session(ta_student: str | None = Cookie(default=None)) -> SessionOut:
    student_id = _require_student(ta_student)
    s = await repo.create_session(student_id, C.DEFAULT_SESSION_TITLE)
    return SessionOut(
        id=s.id,  # type: ignore[arg-type]
        title=s.title,
        created_at=s.created_at,
        updated_at=s.updated_at,
        message_count=0,
    )


@router.get("/sessions/{session_id}", response_model=SessionDetailOut)
async def session_detail(
    session_id: int,
    ta_student: str | None = Cookie(default=None),
) -> SessionDetailOut:
    student_id = _require_student(ta_student)
    s = await _owned_session(session_id, student_id)
    msgs = await repo.list_messages(session_id)
    return SessionDetailOut(
        session=SessionOut(
            id=s.id,  # type: ignore[arg-type]
            title=s.title,
            created_at=s.created_at,
            updated_at=s.updated_at,
            message_count=len(msgs),
        ),
        messages=[
            MessageOut(
                id=m.id,  # type: ignore[arg-type]
                role=m.role,
                content=m.content,
                agent=m.agent,
                created_at=m.created_at,
            )
            for m in msgs
        ],
    )


@router.delete("/sessions/{session_id}", status_code=204)
async def delete_session(
    session_id: int,
    ta_student: str | None = Cookie(default=None),
) -> Response:
    """学生删除自己的会话：软删除，数据仍留在库中，只有教师端能真正清除。"""
    student_id = _require_student(ta_student)
    await _owned_session(session_id, student_id)
    await repo.soft_delete_session(session_id)
    return Response(status_code=204)


# ---------- 我的数据（附录 B5.2 / PRD 13.4）----------
@router.get("/students/me/export")
async def export_me(
    request: Request,
    ta_student: str | None = Cookie(default=None),
) -> JSONResponse:
    """数据可携带权：导出该生全部会话与消息，含自己软删除的会话。"""
    student_id = _require_student(ta_student)
    data = await repo.export_student(student_id)
    if data is None:
        raise HTTPException(status_code=401, detail="need_name")
    await _audit(request, student_id=student_id, action="student_export_self")
    return JSONResponse(
        content=data,
        headers={"Content-Disposition": 'attachment; filename="my-data.json"'},
    )


@router.delete("/students/me", status_code=204)
async def delete_me(
    request: Request,
    response: Response,
    ta_student: str | None = Cookie(default=None),
) -> Response:
    """学生自助删除：硬删除本人全部数据，并清除 cookie。

    学生端的会话删除是软删除（教师仍可见），但"删除我的数据"是数据主体
    请求，语义上必须真的清除，否则等于没删。
    """
    student_id = _require_student(ta_student)
    deleted = await repo.hard_delete_student(student_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="student_not_found")
    await _audit(request, student_id=student_id, action="student_delete_self")
    # 必须复用注入的 response，新建 Response 会丢掉 delete_cookie 的 Set-Cookie
    response.status_code = 204
    response.delete_cookie(key=settings.cookie_name, path="/")
    return response


# ---------- 个人中心 ----------
@router.get("/me/overview", response_model=StudentOverviewOut)
async def my_overview(ta_student: str | None = Cookie(default=None)) -> StudentOverviewOut:
    student_id = _require_student(ta_student)
    stats = await repo.student_overview(student_id)
    return StudentOverviewOut(
        session_count=stats["session_count"],
        turn_count=stats["turn_count"],
        task_count=stats["task_count"],
        active_days=stats["active_days"],
        recent_tasks=[
            RecentTaskOut(task=t["task"], last_at=t["last_at"]) for t in stats["recent_tasks"]
        ],
    )


# ---------- 对话（SSE）----------
@router.post("/sessions/{session_id}/messages")
async def send_message(
    session_id: int,
    body: SendIn,
    ta_student: str | None = Cookie(default=None),
):
    student_id = _require_student(ta_student)
    s = await _owned_session(session_id, student_id)
    llm = get_llm()

    async def event_source():
        try:
            async for ev in chat_stream(llm, settings, s, body.content.strip()):
                yield {
                    "event": ev["event"],
                    "data": json.dumps(ev["data"], ensure_ascii=False),
                }
        except Exception as exc:  # noqa: BLE001
            # 记录调用栈与异常类型，但不记录异常消息/局部变量：
            # SQL 与上游异常的文本可能包含学生消息、请求参数或密钥。
            stack = "".join(traceback.format_list(traceback.extract_tb(exc.__traceback__)))
            logger.error(
                "chat stream failed: session_id=%s exception_type=%s\n%s",
                session_id,
                type(exc).__name__,
                stack,
            )
            yield {
                "event": "error",
                "data": json.dumps({"code": "internal", "retryable": True}),
            }

    return EventSourceResponse(event_source(), ping=15)


@router.get("/health")
async def health() -> dict:
    return {"ok": True, "ts": datetime.now(timezone.utc).isoformat()}
