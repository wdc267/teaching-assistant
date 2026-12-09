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
