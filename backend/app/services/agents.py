"""三个智能体的生成入口（PRD 第 9 节）。

提示词按版本落盘为 .md，改提示词不改代码（便于 A/B 与回溯）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app.config import Settings
from app.domain.enums import Owner
from app.llm.base import ChatLLM, LLMError
from app.services.context import build_agent_messages

PROMPT_DIR = Path(__file__).resolve().parent.parent / "prompts"

PROMPT_FILES: dict[Owner, str] = {
    Owner.GUIDE: "guide.v1.md",
    Owner.STRATEGY: "strategy.v1.md",
    Owner.ENCOURAGE: "encourage.v1.md",
}


@dataclass(frozen=True, slots=True)
class GenRequest:
    owner: Owner
    task: str
    state: str
    core_confusion: str
    first_question: str
    summary: str | None
    history: list[dict[str, str]]
    message: str
    task_card: str = ""
    profile: str = ""
    # 教材 RAG（附录 B4.6）：只注入生成侧，判定侧不可见
    references: str = ""


@lru_cache
def _load(name: str) -> str:
    return (PROMPT_DIR / name).read_text(encoding="utf-8")


def prompt_for(owner: Owner) -> str:
    return _load(PROMPT_FILES[owner])


def build_messages(req: GenRequest) -> list[dict[str, str]]:
    return build_agent_messages(
        system_prompt=prompt_for(req.owner),
        task=req.task,
        state=req.state,
        core_confusion=req.core_confusion,
        first_question=req.first_question,
        summary=req.summary,
        history=req.history,
        message=req.message,
        task_card=req.task_card,
        profile=req.profile,
        references=req.references,
    )


async def stream_reply(
    llm: ChatLLM,
    settings: Settings,
    req: GenRequest,
    *,
    usage_out: list[dict] | None = None,
) -> AsyncIterator[str]:
    async for chunk in llm.chat_stream(
        build_messages(req),
        model=settings.gen_model,
        temperature=temperature_for(req.owner, settings),
        timeout=settings.gen_timeout,
        max_tokens=settings.gen_max_tokens,
        usage_out=usage_out,
    ):
        yield chunk


def temperature_for(owner: Owner, settings: Settings) -> float:
    # 鼓励语需要一点温度；引导/策略要稳定可测
    return 0.8 if owner is Owner.ENCOURAGE else settings.gen_temperature


__all__ = ["GenRequest", "prompt_for", "build_messages", "stream_reply", "LLMError"]
