"""所有 SQL 只出现在这一层。服务层不写 SQL。"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func
from sqlmodel import col, select

from app.db.models import ChatSession, Message, Student, utcnow
from app.db import session as db_session


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------- 学生 ----------
async def get_or_create_student(name: str) -> Student:
    async with db_session.SessionFactory() as db:
        student = (await db.exec(select(Student).where(Student.name == name))).first()
        if student is None:
            student = Student(name=name)
            db.add(student)
        else:
            student.last_seen_at = _now()
        await db.commit()
        await db.refresh(student)
        return student


async def get_student(student_id: int) -> Student | None:
    async with db_session.SessionFactory() as db:
        return await db.get(Student, student_id)


# ---------- 会话 ----------
async def create_session(student_id: int, title: str = "新的对话") -> ChatSession:
    async with db_session.SessionFactory() as db:
        s = ChatSession(student_id=student_id, title=title)
        db.add(s)
        await db.commit()
        await db.refresh(s)
        return s


async def get_session(session_id: int) -> ChatSession | None:
    async with db_session.SessionFactory() as db:
        return await db.get(ChatSession, session_id)


async def latest_session(student_id: int) -> ChatSession | None:
    async with db_session.SessionFactory() as db:
        stmt = (
            select(ChatSession)
            .where(ChatSession.student_id == student_id, col(ChatSession.deleted_at).is_(None))
            .order_by(col(ChatSession.updated_at).desc())
            .limit(1)
        )
        return (await db.exec(stmt)).first()


async def list_sessions(
    student_id: int, *, cursor: tuple[float, int] | None = None, limit: int = 20
) -> list[tuple[ChatSession, int]]:
    """按 updated_at 倒序游标分页，返回 (会话, 消息数)。"""
    async with db_session.SessionFactory() as db:
        count_sub = (
            select(col(Message.session_id), func.count().label("n"))
            .group_by(col(Message.session_id))
            .subquery()
        )
        stmt = (
            select(ChatSession, func.coalesce(count_sub.c.n, 0))
            .outerjoin(count_sub, count_sub.c.session_id == ChatSession.id)
            .where(ChatSession.student_id == student_id, col(ChatSession.deleted_at).is_(None))
            .order_by(col(ChatSession.updated_at).desc(), col(ChatSession.id).desc())
            .limit(limit)
        )
        if cursor:
            ts, sid = cursor
            cutoff = datetime.fromtimestamp(ts, tz=timezone.utc)
            stmt = stmt.where(
                (col(ChatSession.updated_at) < cutoff)
                | ((col(ChatSession.updated_at) == cutoff) & (col(ChatSession.id) < sid))
            )
        rows = (await db.exec(stmt)).all()
        return [(row[0], int(row[1])) for row in rows]


async def update_session_state(
    session_id: int,
    *,
    state: str,
    wrong_streak: int,
    correct_streak: int,
    task: str | None = None,
    core_confusion: str | None = None,
    title: str | None = None,
) -> None:
    async with db_session.SessionFactory() as db:
        s = await db.get(ChatSession, session_id)
        if s is None:
            return
        s.state = state
        s.wrong_streak = wrong_streak
        s.correct_streak = correct_streak
        if task is not None:
            s.task = task
        if core_confusion is not None:
            s.core_confusion = core_confusion
        if title is not None:
            s.title = title
        s.updated_at = _now()
        await db.commit()


async def rename_session(session_id: int, title: str) -> None:
    async with db_session.SessionFactory() as db:
        s = await db.get(ChatSession, session_id)
        if s is not None:
            s.title = title
            s.updated_at = _now()
            await db.commit()


# ---------- 消息 ----------
async def list_messages(session_id: int, limit: int = 500) -> list[Message]:
    async with db_session.SessionFactory() as db:
        stmt = (
            select(Message)
            .where(Message.session_id == session_id)
            .order_by(col(Message.id))
            .limit(limit)
        )
        return list((await db.exec(stmt)).all())


async def count_messages(session_id: int) -> int:
    async with db_session.SessionFactory() as db:
        stmt = select(func.count()).select_from(Message).where(Message.session_id == session_id)
        return int((await db.exec(stmt)).one())


async def add_message(
    session_id: int,
    *,
    role: str,
    content: str,
    agent: str | None = None,
    intent: str | None = None,
    verdict: str | None = None,
    confidence: float | None = None,
    core_confusion: str | None = None,
    state_before: str | None = None,
    state_after: str | None = None,
    guard_hit: bool = False,
    latency_ms: int | None = None,
) -> Message:
    async with db_session.SessionFactory() as db:
        m = Message(
            session_id=session_id,
            role=role,
            content=content,
            agent=agent,
            intent=intent,
            verdict=verdict,
            confidence=confidence,
            core_confusion=core_confusion,
            state_before=state_before,
            state_after=state_after,
            guard_hit=guard_hit,
            latency_ms=latency_ms,
        )
        db.add(m)
        await db.commit()
        await db.refresh(m)
        return m
