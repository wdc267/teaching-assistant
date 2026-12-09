from __future__ import annotations

from itsdangerous import BadSignature, URLSafeSerializer

from app.config import get_settings
from app.llm.base import ChatLLM
from app.llm.openai_compat import OpenAICompatLLM

_settings = get_settings()
_serializer = URLSafeSerializer(_settings.session_secret, salt="student-session")
_llm: ChatLLM | None = None


def sign_student_id(student_id: int) -> str:
    return _serializer.dumps(student_id)


def read_student_id(token: str | None) -> int | None:
    if not token:
        return None
    try:
        value = _serializer.loads(token)
        return int(value)
    except (BadSignature, ValueError, TypeError):
        return None


def get_llm() -> ChatLLM:
    """单例，可被测试替换（app.dependency_overrides 或直接 monkeypatch）。"""
    global _llm
    if _llm is None:
        _llm = OpenAICompatLLM(_settings)
    return _llm


def set_llm(llm: ChatLLM | None) -> None:
    global _llm
    _llm = llm
