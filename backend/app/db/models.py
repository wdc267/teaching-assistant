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


class KbBook(SQLModel, table=True):
    """教材知识库的书目（附录 B4.6）。当前只收录一本教材。"""

    __tablename__ = "kb_books"

    id: int | None = Field(default=None, primary_key=True)
    title: str = Field(default="", max_length=200)
    edition: str = Field(default="", max_length=100)
    # PDF 字节哈希：重复导入时先删后插的幂等键
    source_hash: str = Field(index=True, unique=True, max_length=64)
    page_count: int = Field(default=0)
    # 入库时使用的 embedding 模型；与运行时配置不一致则跳过向量召回
    embedding_model: str = Field(default="", max_length=100)
    created_at: datetime = Field(default_factory=utcnow)


class KbChunk(SQLModel, table=True):
    """教材切片。只有 ``prose`` 会进 FTS 索引与生成上下文。"""

    __tablename__ = "kb_chunks"

    id: int | None = Field(default=None, primary_key=True)
    book_id: int = Field(foreign_key="kb_books.id", index=True)
    part: str = Field(default="", max_length=100)
    chapter: str = Field(default="", max_length=100)
    section_no: str = Field(default="", max_length=16, index=True)
    section_title: str = Field(default="", max_length=120)
    page_start: int = Field(default=0)
    page_end: int = Field(default=0)
    chunk_type: str = Field(default="prose", max_length=16, index=True)
    content: str
    content_fts: str = Field(default="")
    # 归一化 float32 BLOB；非 prose 或 --no-embedding 入库时保持 NULL
    embedding: bytes | None = Field(default=None)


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
    # 生成本轮的 token 用量（附录 B5.3）：只记录，不做金额换算。
    # 形如 {"model": "...", "calls": 1, "prompt_tokens": 812, "completion_tokens": 96}
    usage_json: str | None = Field(default=None)

    created_at: datetime = Field(default_factory=utcnow, index=True)


class AuditLog(SQLModel, table=True):
    """合规审计（附录 B6.7）：谁在什么时候看过/导出/删除了什么。

    只记 ID 与动作名，绝不写消息正文——审计表本身不是数据副本。
    """

    __tablename__ = "audit"

    id: int | None = Field(default=None, primary_key=True)
    actor_type: str = Field(max_length=16)  # teacher | student
    actor_id: str | None = Field(default=None, max_length=64)
    action: str = Field(max_length=48, index=True)
    target_type: str | None = Field(default=None, max_length=24)
    target_id: str | None = Field(default=None, max_length=64)
    ip: str | None = Field(default=None, max_length=64)
    created_at: datetime = Field(default_factory=utcnow, index=True)
