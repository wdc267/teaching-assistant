"""滚动摘要（PRD 8.3）：上下文超过阈值时压缩较早的消息。

设计取舍：摘要是降本手段，不是正确性依赖；但"历史全部丢失"才是正确性事故。
因此采用两级兜底：

1. 模型摘要失败 → 抽取式压缩（学生消息全文 + 助手消息首句），不调模型，必然成功；
2. 抽取式仍超长 → 从旧到新丢弃整轮消息。

模型摘要走纯文本通道（``chat_text``），不能走 ``chat_json``——摘要提示词要求
输出纯文本，强制 JSON 会让模型返回无法解析的内容。
"""

from __future__ import annotations

import logging

from app.config import Settings
from app.llm.base import ChatLLM, LLMError
from app.services.context import SUMMARY_KEEP_RECENT

logger = logging.getLogger(__name__)

# sessions.summary 列长度上限（models.py）
SUMMARY_MAX_CHARS = 1000
# 抽取式兜底时，助手消息只保留首句，且不超过这么多字
_ASSISTANT_HEAD_CHARS = 40
_SENTENCE_END = "。！？!?\n"

SUMMARY_PROMPT = (
    "你是课堂对话记录压缩器。请把下面的对话压缩成不超过300字的摘要，"
    "保留：学生当前在做的题目、已确认的正确尝试、仍存在的卡点、"
    "系统已经给过的引导方向。不要添加任何新的解题建议，只做压缩。"
    "直接输出摘要正文，不要输出 JSON、标题或任何解释。"
)


def _render(history: list[dict[str, str]]) -> str:
    return "\n".join(
        f"{'学生' if m['role'] == 'user' else '助手'}：{m['content']}" for m in history
    )


def _clip_tail(text: str, limit: int) -> str:
    """超长时保留尾部——摘要最重要的是"最近发生了什么"。"""
    return text if len(text) <= limit else "…" + text[-(limit - 1) :]


def _drop_oldest_rounds(history: list[dict[str, str]]) -> list[dict[str, str]]:
    """从旧到新丢掉整轮（一轮 = 学生消息 + 其后紧邻的助手消息）。"""
    return history[2:] if len(history) > 2 else history[-1:]


def _first_sentence(text: str) -> str:
    for i, ch in enumerate(text):
        if ch in _SENTENCE_END:
            return text[: i + 1].strip()
    return text[:_ASSISTANT_HEAD_CHARS]


def extractive_summary(existing_summary: str | None, head: list[dict[str, str]]) -> str:
    """抽取式压缩：不做语义归纳，只保留学生原话与助手回复的首句。"""
    lines: list[str] = []
    if existing_summary:
        lines.append(f"（已有摘要）{existing_summary}")
    for m in head:
        content = " ".join(m["content"].split())
        if m["role"] == "user":
            lines.append(f"学生：{content[:120]}")
        else:
            lines.append(f"助手：{_first_sentence(content)}")
    text = "\n".join(lines)
    # 仍超长：丢弃最早的消息，直到装得下
    while len(text) > SUMMARY_MAX_CHARS and len(lines) > 1:
        lines.pop(1 if existing_summary else 0)
        text = "\n".join(lines)
    return _clip_tail(text, SUMMARY_MAX_CHARS)


async def maybe_summarize(
    llm: ChatLLM,
    settings: Settings,
    *,
    history: list[dict[str, str]],
    existing_summary: str | None,
) -> str | None:
    """历史过长时返回新摘要；否则返回原摘要。永不抛异常。"""
    if len(history) <= SUMMARY_KEEP_RECENT:
        return existing_summary

    head = history[:-SUMMARY_KEEP_RECENT]
    payload = (f"已有摘要：{existing_summary}\n\n" if existing_summary else "") + _render(head)
    try:
        text = await llm.chat_text(
            [
                {"role": "system", "content": SUMMARY_PROMPT},
                {"role": "user", "content": payload},
            ],
            model=settings.judge_model,
            temperature=0.0,
            timeout=settings.summary_timeout,
            max_tokens=settings.summary_max_tokens,
        )
    except LLMError as exc:
        logger.warning("summary failed, fallback to extractive: %s", exc)
        return extractive_summary(existing_summary, head)

    text = text.strip()
    if not text:
        logger.warning("summary returned empty, fallback to extractive")
        return extractive_summary(existing_summary, head)
    return text[:SUMMARY_MAX_CHARS]
