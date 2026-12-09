from __future__ import annotations

from datetime import datetime, timezone

from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Student(SQLModel, table=True):
    __tablename__ = "students"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(index=True, unique=True, max_length=20)
    created_at: datetime = Field(default_factory=utcnow)
    last_seen_at: datetime = Field(default_factory=utcnow)


class ChatSession(SQLModel, table=True):
    __tablename__ = "sessions"

    id: int | None = Field(default=None, primary_key=True)
    student_id: int = Field(foreign_key="students.id", index=True)
    title: str = Field(default="新的对话", max_length=60)

    state: str = Field(default="guide")
    wrong_streak: int = Field(default=0)
    correct_streak: int = Field(default=0)
    task: str | None = Field(default=None, max_length=60)
    core_confusion: str | None = Field(default=None, max_length=200)
    summary: str | None = Field(default=None, max_length=1000)
    # 结构化任务卡（附录 B2.4）：JSON 字符串，见 services/memory.py
    task_card: str | None = Field(default=None)

    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow, index=True)
    deleted_at: datetime | None = Field(default=None)


class StudentProfile(SQLModel, table=True):
    """跨会话长期画像（附录 B2.5/B2.6）。

    只保存聚合结果，不保存原文；数据来源是该生最近 K 个会话。
    """

    __tablename__ = "student_profiles"

    student_id: int = Field(foreign_key="students.id", primary_key=True)
    common_errors: str = Field(default="[]")  # JSON list[str]
    completed_topics: str = Field(default="[]")  # JSON list[str]
    scaffold_dependency: float = Field(default=0.0)
    updated_at: datetime = Field(default_factory=utcnow)


class Message(SQLModel, table=True):
    __tablename__ = "messages"

    id: int | None = Field(default=None, primary_key=True)
    session_id: int = Field(foreign_key="sessions.id", index=True)

    role: str = Field(max_length=16)  # user | assistant
    agent: str | None = Field(default=None, max_length=16)  # guide/strategy/encourage/fixed
    content: str

    # 判定留痕（PRD 8.4 / A20）
    intent: str | None = Field(default=None, max_length=24)
    verdict: str | None = Field(default=None, max_length=16)
    confidence: float | None = Field(default=None)
    # 本轮判定的卡点：逐轮留痕，教研可回溯卡点迁移（不只保留最新一条）
    core_confusion: str | None = Field(default=None, max_length=100)
    state_before: str | None = Field(default=None, max_length=16)
    state_after: str | None = Field(default=None, max_length=16)
    guard_hit: bool = Field(default=False)
    latency_ms: int | None = Field(default=None)

    created_at: datetime = Field(default_factory=utcnow, index=True)
