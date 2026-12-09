from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class LookupIn(BaseModel):
    name: str = Field(min_length=1, max_length=20)


class StudentOut(BaseModel):
    student_id: int
    name: str
    active_session_id: int | None = None


class SessionOut(BaseModel):
    id: int
    title: str
    created_at: datetime
    updated_at: datetime
    message_count: int = 0


class SessionListOut(BaseModel):
    items: list[SessionOut]
    next_cursor: str | None = None


class MessageOut(BaseModel):
    id: int
    role: str
    content: str
    agent: str | None = None
    created_at: datetime


class SessionDetailOut(BaseModel):
    session: SessionOut
    messages: list[MessageOut]


class SendIn(BaseModel):
    content: str = Field(min_length=1, max_length=4000)


class RecentTaskOut(BaseModel):
    task: str
    last_at: datetime


# ---------- 教师端 ----------
class TeacherLoginIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class TeacherStudentRow(BaseModel):
    student_id: int
    name: str
    turn_count: int
    task_count: int
    last_seen_at: datetime
    last_active_at: datetime | None = None
    state: str | None = None
    wrong_streak: int = 0
    correct_streak: int = 0


class TeacherStudentListOut(BaseModel):
    items: list[TeacherStudentRow]


class TeacherStudentInfo(BaseModel):
    student_id: int
    name: str
    created_at: datetime
    last_seen_at: datetime


class TeacherStudentStats(BaseModel):
    session_count: int
    deleted_session_count: int
    turn_count: int
    task_count: int


class TeacherSessionRow(BaseModel):
    id: int
    title: str
    state: str
    wrong_streak: int
    correct_streak: int
    task: str | None = None
    core_confusion: str | None = None
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None
    message_count: int


class TeacherStudentDetailOut(BaseModel):
    student: TeacherStudentInfo
    stats: TeacherStudentStats
    sessions: list[TeacherSessionRow]


class TeacherSessionInfo(BaseModel):
    id: int
    student_id: int
    student_name: str
    title: str
    state: str
    wrong_streak: int
    correct_streak: int
    task: str | None = None
    core_confusion: str | None = None
    summary: str | None = None
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None


class TeacherMessageOut(BaseModel):
    id: int
    role: str
    content: str
    agent: str | None = None
    intent: str | None = None
    verdict: str | None = None
    confidence: float | None = None
    core_confusion: str | None = None
    state_before: str | None = None
    state_after: str | None = None
    guard_hit: bool = False
    latency_ms: int | None = None
    created_at: datetime


class TeacherSessionDetailOut(BaseModel):
    session: TeacherSessionInfo
    messages: list[TeacherMessageOut]


class StudentOverviewOut(BaseModel):
    """个人中心可见指标：只有正向结果，不含内部状态机计数（PRD 10.2）。"""

    session_count: int
    turn_count: int
    task_count: int
    active_days: int
    recent_tasks: list[RecentTaskOut]
