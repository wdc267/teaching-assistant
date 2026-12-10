"""教师端 HTTP 接口。

与学生会话完全隔离：
- 独立 cookie（不同 salt），学生 cookie 无法通过教师鉴权，反之亦然
- 未配置 TEACHER_PASSWORD 时整体关闭（503），不暴露空口令入口
- 提供学生端拿不到的字段：状态机计数、已软删除会话、逐轮判定留痕
"""

from __future__ import annotations

import csv
import io

import logging

from fastapi import APIRouter, Cookie, HTTPException, Request, Response
from fastapi.responses import StreamingResponse

from app.api import teacher_auth
from app.api.schemas import (
    TeacherLoginIn,
    TeacherMessageOut,
    TeacherSessionDetailOut,
    TeacherSessionInfo,
    TeacherSessionRow,
    TeacherStudentDetailOut,
    TeacherStudentInfo,
    TeacherStudentListOut,
    TeacherStudentRow,
    TeacherStudentStats,
)
from app.config import get_settings
from app.db import repo

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/teacher")
settings = get_settings()


async def _audit(
    request: Request | None,
    *,
    action: str,
    target_type: str | None = None,
    target_id: str | int | None = None,
) -> None:
    """教师侧留痕（附录 B6.7）。审计失败绝不影响请求。"""
    try:
        await repo.add_audit(
            actor_type="teacher",
            actor_id="single-password",
            action=action,
            target_type=target_type,
            target_id=str(target_id) if target_id is not None else None,
            ip=request.client.host if request and request.client else None,
        )
    except Exception:  # noqa: BLE001
        logger.warning("audit write failed: action=%s", action, exc_info=True)


def _require_teacher(token: str | None) -> None:
    if not teacher_auth.teacher_enabled():
        raise HTTPException(status_code=503, detail="teacher_disabled")
    if not teacher_auth.read_teacher_token(token):
        raise HTTPException(status_code=401, detail="teacher_login_required")


@router.post("/login")
async def login(
    body: TeacherLoginIn, request: Request, response: Response
) -> dict:
    if not teacher_auth.teacher_enabled():
        raise HTTPException(status_code=503, detail="teacher_disabled")
    if not teacher_auth.check_password(body.password):
        await _audit(request, action="teacher_login_failed")
        raise HTTPException(status_code=401, detail="bad_password")
    await _audit(request, action="teacher_login")
    response.set_cookie(
        key=settings.teacher_cookie_name,
        value=teacher_auth.sign_teacher_token(),
        max_age=settings.teacher_cookie_max_age,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return {"ok": True}


@router.post("/logout")
async def logout(response: Response) -> dict:
    response.delete_cookie(key=settings.teacher_cookie_name, path="/")
    return {"ok": True}


@router.get("/me")
async def me(ta_teacher: str | None = Cookie(default=None)) -> dict:
    _require_teacher(ta_teacher)
    return {"ok": True, "enabled": True}


@router.get("/students", response_model=TeacherStudentListOut)
async def students(ta_teacher: str | None = Cookie(default=None)) -> TeacherStudentListOut:
    _require_teacher(ta_teacher)
    rows = await repo.list_students_with_stats()
    return TeacherStudentListOut(
        items=[TeacherStudentRow(**r) for r in rows]
    )


@router.get("/students/{student_id}", response_model=TeacherStudentDetailOut)
async def student_detail(
    student_id: int,
    request: Request,
    ta_teacher: str | None = Cookie(default=None),
) -> TeacherStudentDetailOut:
    _require_teacher(ta_teacher)
    detail = await repo.teacher_student_detail(student_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="student_not_found")
    await _audit(request, action="teacher_view_student", target_type="student",
                 target_id=student_id)
    return TeacherStudentDetailOut(
        student=TeacherStudentInfo(**detail["student"]),
        stats=TeacherStudentStats(**detail["stats"]),
        sessions=[TeacherSessionRow(**s) for s in detail["sessions"]],
    )


@router.delete("/students/{student_id}", status_code=204)
async def delete_student(
    student_id: int,
    request: Request,
    ta_teacher: str | None = Cookie(default=None),
) -> Response:
    """合规删除：该生全部会话与消息一并清除，不可恢复。"""
    _require_teacher(ta_teacher)
    if not await repo.hard_delete_student(student_id):
        raise HTTPException(status_code=404, detail="student_not_found")
    await _audit(request, action="teacher_delete_student", target_type="student",
                 target_id=student_id)
    return Response(status_code=204)


@router.get("/sessions/{session_id}", response_model=TeacherSessionDetailOut)
async def session_detail(
    session_id: int,
    request: Request,
    ta_teacher: str | None = Cookie(default=None),
) -> TeacherSessionDetailOut:
    _require_teacher(ta_teacher)
    detail = await repo.teacher_session_detail(session_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="session_not_found")
    await _audit(request, action="teacher_view_session", target_type="session",
                 target_id=session_id)
    return TeacherSessionDetailOut(
        session=TeacherSessionInfo(**detail["session"]),
        messages=[TeacherMessageOut(**m) for m in detail["messages"]],
    )


@router.delete("/sessions/{session_id}", status_code=204)
async def delete_session(
    session_id: int,
    request: Request,
    ta_teacher: str | None = Cookie(default=None),
) -> Response:
    """真正的清除。学生端的软删除也在这里彻底去除。"""
    _require_teacher(ta_teacher)
    if not await repo.hard_delete_session(session_id):
        raise HTTPException(status_code=404, detail="session_not_found")
    await _audit(request, action="teacher_delete_session", target_type="session",
                 target_id=session_id)
    return Response(status_code=204)


_EXPORT_COLUMNS = [
    "student_name", "student_id", "session_id", "session_title", "session_deleted",
    "message_id", "role", "agent", "intent", "verdict", "confidence", "core_confusion",
    "state_before", "state_after", "guard_hit", "latency_ms", "content", "created_at",
]


@router.get("/export.csv")
async def export_csv(
    request: Request,
    anonymize: int = 0,
    ta_teacher: str | None = Cookie(default=None),
):
    """全量导出。anonymize=1 时姓名替换为哈希（PRD 13.4 脱敏导出）。"""
    _require_teacher(ta_teacher)
    rows = await repo.export_rows()
    await _audit(
        request,
        action="teacher_export_anonymized" if anonymize else "teacher_export",
        target_type="export",
        target_id=f"{len(rows)} rows",
    )

    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=_EXPORT_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        if anonymize:
            row = {**row, "student_name": teacher_auth.anonymize(row["student_name"])}
        writer.writerow(row)
    buffer.seek(0)
    # BOM：Excel 直接双击打开中文不乱码
    payload = "﻿" + buffer.getvalue()
    filename = "students-anonymized.csv" if anonymize else "students.csv"
    return StreamingResponse(
        iter([payload]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
