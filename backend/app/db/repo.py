"""所有 SQL 只出现在这一层。服务层不写 SQL。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy import delete, func, text
from sqlmodel import col, select

from app.db.models import (
    AuditLog,
    ChatSession,
    Message,
    Student,
    StudentProfile,
    utcnow,
)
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
    task_card: str | None = None,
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
        if task_card is not None:
            s.task_card = task_card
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


async def soft_delete_session(session_id: int) -> bool:
    """学生可见范围内删除会话：置 deleted_at，消息与统计仍留在库里。

    真正的清除只能由教师端执行（PRD 13.4 / B5.2），学生侧不提供硬删除。
    """
    async with db_session.SessionFactory() as db:
        s = await db.get(ChatSession, session_id)
        if s is None or s.deleted_at is not None:
            return False
        s.deleted_at = _now()
        await db.commit()
        return True


# ---------- 长期画像（B2.5/B2.6） ----------
async def profile_rows(
    student_id: int,
    *,
    exclude_session_id: int | None = None,
    limit_sessions: int = 20,
) -> list[dict]:
    """取最近 N 个会话及其判定摘要字段，供 services/memory.build_profile 聚合。

    只查画像需要的五列，不加载消息正文：20 个会话的代码可能很大。
    删除的会话不计入；当前会话也排除，避免占掉一个窗口名额。
    """
    async with db_session.SessionFactory() as db:
        conditions = [
            ChatSession.student_id == student_id,
            col(ChatSession.deleted_at).is_(None),
        ]
        if exclude_session_id is not None:
            conditions.append(ChatSession.id != exclude_session_id)
        stmt = (
            select(ChatSession)
            .where(*conditions)
            .order_by(col(ChatSession.updated_at).desc(), col(ChatSession.id).desc())
            .limit(limit_sessions)
        )
        sessions = list((await db.exec(stmt)).all())
        if not sessions:
            return []

        ids = [s.id for s in sessions]
        rows = (
            await db.exec(
                select(
                    Message.session_id,
                    Message.agent,
                    Message.verdict,
                    Message.core_confusion,
                    Message.state_after,
                ).where(col(Message.session_id).in_(ids))
            )
        ).all()

        grouped: dict[int, list[dict]] = {sid: [] for sid in ids}
        for session_id, agent, verdict, core_confusion, state_after in rows:
            grouped[session_id].append(
                {
                    "agent": agent,
                    "verdict": verdict,
                    "core_confusion": core_confusion,
                    "state_after": state_after,
                }
            )
        return [{"task": s.task, "messages": grouped[s.id]} for s in sessions]


async def upsert_profile(student_id: int, profile: dict) -> None:
    async with db_session.SessionFactory() as db:
        row = await db.get(StudentProfile, student_id)
        if row is None:
            row = StudentProfile(student_id=student_id)
            db.add(row)
        row.common_errors = json.dumps(
            profile.get("common_errors", []), ensure_ascii=False
        )
        row.completed_topics = json.dumps(
            profile.get("completed_topics", []), ensure_ascii=False
        )
        row.scaffold_dependency = float(profile.get("scaffold_dependency", 0.0))
        row.updated_at = _now()
        await db.commit()


# ---------- 个人中心统计 ----------
async def student_overview(student_id: int) -> dict:
    """学生可见的学习概览。

    按 PRD 10.2，不返回 wrong_streak / correct_streak / state 等
    会让学生感知"被升级/降级"的内部指标，只给正向结果。
    """
    async with db_session.SessionFactory() as db:
        live = ChatSession.student_id == student_id, col(ChatSession.deleted_at).is_(None)

        session_count = int(
            (await db.exec(select(func.count()).select_from(ChatSession).where(*live))).one()
        )

        # 轮次 = 学生消息条数；只统计未删除会话
        turn_count = int(
            (
                await db.exec(
                    select(func.count())
                    .select_from(Message)
                    .join(ChatSession, col(Message.session_id) == col(ChatSession.id))
                    .where(*live, Message.role == "user")
                )
            ).one()
        )

        # 任务数 = 会话上识别出的不同题目数（排除空值）
        task_count = int(
            (
                await db.exec(
                    select(func.count(func.distinct(col(ChatSession.task)))).where(
                        *live, col(ChatSession.task).is_not(None), col(ChatSession.task) != ""
                    )
                )
            ).one()
        )

        # 活跃天数 = 学生消息覆盖的不同日期（按 UTC 日期近似）
        active_days = int(
            (
                await db.exec(
                    select(func.count(func.distinct(func.date(col(Message.created_at)))))
                    .select_from(Message)
                    .join(ChatSession, col(Message.session_id) == col(ChatSession.id))
                    .where(*live, Message.role == "user")
                )
            ).one()
        )

        recent_tasks = [
            {"task": t, "last_at": ts}
            for t, ts in (
                await db.exec(
                    select(col(ChatSession.task), func.max(col(ChatSession.updated_at)))
                    .where(*live, col(ChatSession.task).is_not(None), col(ChatSession.task) != "")
                    .group_by(col(ChatSession.task))
                    .order_by(func.max(col(ChatSession.updated_at)).desc())
                    .limit(5)
                )
            ).all()
        ]

        return {
            "session_count": session_count,
            "turn_count": turn_count,
            "task_count": task_count,
            "active_days": active_days,
            "recent_tasks": recent_tasks,
        }


# ---------- 教师端 ----------
# 教师可见范围与学生的唯一区别：教师能看到状态机指标与已软删除的会话。
async def list_students_with_stats() -> list[dict]:
    """全班学生列表。按最近活跃倒序，统计口径与个人中心一致。"""
    async with db_session.SessionFactory() as db:
        live = col(ChatSession.deleted_at).is_(None)
        students = (
            await db.exec(select(Student).order_by(col(Student.last_seen_at).desc()))
        ).all()

        # 一次聚合出所有学生的轮次与题目数，避免 N+1
        per_student = {}
        rows = (
            await db.exec(
                select(
                    ChatSession.student_id,
                    func.count(func.distinct(col(ChatSession.task))).label("tasks"),
                    func.max(col(ChatSession.updated_at)).label("last_at"),
                )
                .where(live)
                .group_by(col(ChatSession.student_id))
            )
        ).all()
        for student_id, tasks, last_at in rows:
            per_student[student_id] = {"task_count": int(tasks), "last_at": last_at}

        turns = {}
        rows = (
            await db.exec(
                select(
                    ChatSession.student_id,
                    func.count().label("n"),
                )
                .select_from(Message)
                .join(ChatSession, col(Message.session_id) == col(ChatSession.id))
                .where(live, Message.role == "user")
                .group_by(col(ChatSession.student_id))
            )
        ).all()
        for student_id, n in rows:
            turns[student_id] = int(n)

        # 当前状态取该生"最近一个未删除会话"
        states = {}
        rows = (
            await db.exec(
                select(ChatSession.student_id, ChatSession.state, ChatSession.wrong_streak,
                       ChatSession.correct_streak, ChatSession.updated_at)
                .where(live)
                .order_by(col(ChatSession.updated_at))
            )
        ).all()
        for student_id, state, wrong, correct, _ts in rows:
            states[student_id] = {"state": state, "wrong_streak": wrong,
                                  "correct_streak": correct}

        out = []
        for s in students:
            stat = per_student.get(s.id, {})
            out.append({
                "student_id": s.id,
                "name": s.name,
                "last_seen_at": s.last_seen_at,
                "turn_count": turns.get(s.id, 0),
                "task_count": stat.get("task_count", 0),
                "last_active_at": stat.get("last_at"),
                **(states.get(s.id) or {"state": None, "wrong_streak": 0,
                                        "correct_streak": 0}),
            })
        # 无会话的学生排后面，有活动的按最后活跃时间倒序
        out.sort(key=lambda r: (r["last_active_at"] is None,
                                -(r["last_active_at"].timestamp() if r["last_active_at"] else 0)))
        return out


async def teacher_student_detail(student_id: int) -> dict | None:
    """学生详情：包含已软删除的会话，教师需要看到"学生删了什么"。"""
    async with db_session.SessionFactory() as db:
        student = await db.get(Student, student_id)
        if student is None:
            return None

        count_sub = (
            select(col(Message.session_id), func.count().label("n"))
            .group_by(col(Message.session_id))
            .subquery()
        )
        rows = (
            await db.exec(
                select(ChatSession, func.coalesce(count_sub.c.n, 0))
                .outerjoin(count_sub, count_sub.c.session_id == ChatSession.id)
                .where(ChatSession.student_id == student_id)
                .order_by(col(ChatSession.updated_at).desc())
            )
        ).all()

        sessions = [
            {
                "id": s.id,
                "title": s.title,
                "state": s.state,
                "wrong_streak": s.wrong_streak,
                "correct_streak": s.correct_streak,
                "task": s.task,
                "core_confusion": s.core_confusion,
                "created_at": s.created_at,
                "updated_at": s.updated_at,
                "deleted_at": s.deleted_at,
                "message_count": int(n),
            }
            for s, n in rows
        ]

        live_sessions = [x for x in sessions if x["deleted_at"] is None]
        turn_count = int(
            (
                await db.exec(
                    select(func.count())
                    .select_from(Message)
                    .join(ChatSession, col(Message.session_id) == col(ChatSession.id))
                    .where(ChatSession.student_id == student_id,
                           ChatSession.deleted_at.is_(None),
                           Message.role == "user")
                )
            ).one()
        )
        return {
            "student": {
                "student_id": student.id,
                "name": student.name,
                "created_at": student.created_at,
                "last_seen_at": student.last_seen_at,
            },
            "stats": {
                "session_count": len(live_sessions),
                "deleted_session_count": len(sessions) - len(live_sessions),
                "turn_count": turn_count,
                "task_count": len({
                    x["task"] for x in live_sessions if x["task"]
                }),
            },
            "sessions": sessions,
        }


async def teacher_session_detail(session_id: int) -> dict | None:
    """会话详情：逐条消息 + 每轮判定留痕（PRD A20 / A25 的教师侧视图）。"""
    async with db_session.SessionFactory() as db:
        s = await db.get(ChatSession, session_id)
        if s is None:
            return None
        student = await db.get(Student, s.student_id)
        msgs = (
            await db.exec(
                select(Message).where(Message.session_id == session_id).order_by(col(Message.id))
            )
        ).all()
        return {
            "session": {
                "id": s.id,
                "student_id": s.student_id,
                "student_name": student.name if student else "",
                "title": s.title,
                "state": s.state,
                "wrong_streak": s.wrong_streak,
                "correct_streak": s.correct_streak,
                "task": s.task,
                "core_confusion": s.core_confusion,
                "summary": s.summary,
                "created_at": s.created_at,
                "updated_at": s.updated_at,
                "deleted_at": s.deleted_at,
            },
            "messages": [
                {
                    "id": m.id,
                    "role": m.role,
                    "content": m.content,
                    "agent": m.agent,
                    "intent": m.intent,
                    "verdict": m.verdict,
                    "confidence": m.confidence,
                    "core_confusion": m.core_confusion,
                    "state_before": m.state_before,
                    "state_after": m.state_after,
                    "guard_hit": m.guard_hit,
                    "latency_ms": m.latency_ms,
                    "created_at": m.created_at,
                }
                for m in msgs
            ],
        }


async def hard_delete_session(session_id: int) -> bool:
    """真正的清除：消息与会话一起删除，不可恢复。仅教师端调用。"""
    async with db_session.SessionFactory() as db:
        s = await db.get(ChatSession, session_id)
        if s is None:
            return False
        await db.exec(delete(Message).where(col(Message.session_id) == session_id))
        await db.delete(s)
        await db.commit()
        return True


async def hard_delete_student(student_id: int) -> bool:
    """合规删除（PRD 13.4）：该生全部会话与消息一并清除。"""
    async with db_session.SessionFactory() as db:
        student = await db.get(Student, student_id)
        if student is None:
            return False
        session_ids = (
            await db.exec(select(col(ChatSession.id)).where(ChatSession.student_id == student_id))
        ).all()
        if session_ids:
            await db.exec(delete(Message).where(col(Message.session_id).in_(session_ids)))
            await db.exec(delete(ChatSession).where(ChatSession.student_id == student_id))
        await db.exec(delete(StudentProfile).where(StudentProfile.student_id == student_id))
        await db.delete(student)
        await db.commit()
        return True


async def export_rows() -> list[dict]:
    """导出用扁平表：一行一条消息，带学生、会话与判定留痕。"""
    async with db_session.SessionFactory() as db:
        rows = (
            await db.exec(
                select(Message, ChatSession, Student)
                .join(ChatSession, col(Message.session_id) == col(ChatSession.id))
                .join(Student, col(ChatSession.student_id) == col(Student.id))
                .order_by(col(Message.id))
            )
        ).all()
        return [
            {
                "student_name": st.name,
                "student_id": st.id,
                "session_id": se.id,
                "session_title": se.title,
                "session_deleted": se.deleted_at is not None,
                "message_id": m.id,
                "role": m.role,
                "agent": m.agent,
                "intent": m.intent,
                "verdict": m.verdict,
                "confidence": m.confidence,
                "core_confusion": m.core_confusion or "",
                "state_before": m.state_before,
                "state_after": m.state_after,
                "guard_hit": int(m.guard_hit),
                "latency_ms": m.latency_ms,
                "content": m.content,
                "created_at": m.created_at.isoformat(),
            }
            for m, se, st in rows
        ]


def _message_export(m: Message) -> dict:
    return {
        "message_id": m.id,
        "role": m.role,
        "agent": m.agent,
        "content": m.content,
        "intent": m.intent,
        "verdict": m.verdict,
        "confidence": m.confidence,
        "core_confusion": m.core_confusion,
        "state_before": m.state_before,
        "state_after": m.state_after,
        "guard_hit": bool(m.guard_hit),
        "latency_ms": m.latency_ms,
        "created_at": m.created_at.isoformat(),
    }


async def export_student(student_id: int) -> dict | None:
    """学生自助导出（附录 B5.2 / PRD 13.4 数据可携带权）。

    返回该生**全部**会话与消息，包含学生自己软删除的会话（带 ``deleted``
    标记）——"我删掉的内容"仍是该生数据的一部分，隐瞒它等于不完整的导出。
    字段风格与 ``export_rows`` 保持一致，只是组织成嵌套结构。
    """
    async with db_session.SessionFactory() as db:
        student = await db.get(Student, student_id)
        if student is None:
            return None

        sessions = list(
            (
                await db.exec(
                    select(ChatSession)
                    .where(ChatSession.student_id == student_id)
                    .order_by(col(ChatSession.id))
                )
            ).all()
        )
        msgs = (
            await db.exec(
                select(Message)
                .join(ChatSession, col(Message.session_id) == col(ChatSession.id))
                .where(ChatSession.student_id == student_id)
                .order_by(col(Message.id))
            )
        ).all()

        grouped: dict[int, list[dict]] = {s.id: [] for s in sessions}  # type: ignore[misc]
        for m in msgs:
            grouped.setdefault(m.session_id, []).append(_message_export(m))

        return {
            "exported_at": _now().isoformat(),
            "student": {
                "student_id": student.id,
                "name": student.name,
                "created_at": student.created_at.isoformat(),
                "last_seen_at": student.last_seen_at.isoformat(),
            },
            "sessions": [
                {
                    "session_id": s.id,
                    "title": s.title,
                    "created_at": s.created_at.isoformat(),
                    "updated_at": s.updated_at.isoformat(),
                    "deleted": s.deleted_at is not None,
                    "deleted_at": s.deleted_at.isoformat() if s.deleted_at else None,
                    "messages": grouped.get(s.id, []),
                }
                for s in sessions
            ],
        }


# ---------- 审计（附录 B6.7） ----------
async def add_audit(
    *,
    actor_type: str,
    action: str,
    actor_id: str | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    ip: str | None = None,
) -> None:
    async with db_session.SessionFactory() as db:
        db.add(
            AuditLog(
                actor_type=actor_type,
                actor_id=actor_id,
                action=action,
                target_type=target_type,
                target_id=target_id,
                ip=ip,
            )
        )
        await db.commit()


async def list_audit(limit: int = 100) -> list[AuditLog]:
    async with db_session.SessionFactory() as db:
        stmt = select(AuditLog).order_by(col(AuditLog.id).desc()).limit(limit)
        return list((await db.exec(stmt)).all())


# ---------- 教材知识库（附录 B4.6） ----------
async def search_kb_chunks(match_query: str, limit: int = 20) -> list[dict]:
    """FTS5 关键词召回，只返回 prose 切片。``match_query`` 由服务层构造。

    ``bm25()`` 返回负值，越小（越负）越相关；调用方负责过滤与融合。
    """
    async with db_session.SessionFactory() as db:
        result = await db.execute(
            text(
                "SELECT c.id, c.section_no, c.section_title, c.content, "
                "       c.content_fts, bm25(kb_chunks_fts) AS score "
                "FROM kb_chunks_fts "
                "JOIN kb_chunks c ON c.id = kb_chunks_fts.chunk_id "
                "WHERE kb_chunks_fts MATCH :q AND c.chunk_type = 'prose' "
                "ORDER BY score LIMIT :limit"
            ),
            {"q": match_query, "limit": int(limit)},
        )
        return [dict(row._mapping) for row in result]


async def load_kb_embeddings(embedding_model: str) -> list[dict]:
    """载入库中与当前模型匹配的 prose 向量。

    536 条切片全量载入约 2 MB，单次查询直接做点积即可；不引入 ANN 索引。
    模型名不一致时返回空，调用方自然退化为 FTS-only。
    """
    if not embedding_model:
        return []
    async with db_session.SessionFactory() as db:
        result = await db.execute(
            text(
                "SELECT c.id, c.section_no, c.section_title, c.content, c.embedding "
                "FROM kb_chunks c "
                "JOIN kb_books b ON b.id = c.book_id "
                "WHERE c.chunk_type = 'prose' "
                "  AND c.embedding IS NOT NULL "
                "  AND b.embedding_model = :model"
            ),
            {"model": embedding_model},
        )
        return [dict(row._mapping) for row in result]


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
    usage_json: str | None = None,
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
            usage_json=usage_json,
        )
        db.add(m)
        await db.commit()
        await db.refresh(m)
        return m
