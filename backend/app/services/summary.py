"""窗口之前历史的摘要（PRD 8.3.2 步 4）：四步管线里唯一会失败、需要兜底的一步。

设计取舍：摘要是降本手段，不是正确性依赖；但"历史静默丢失"才是正确性事故。
因此采用两级兜底：

1. 模型摘要失败 → 抽取式压缩（学生消息全文 + 助手消息首句），不调模型，必然成功；
2. 抽取式仍超长 → 从旧到新丢弃整轮消息。

模型摘要走纯文本通道（``chat_text``），不能走 ``chat_json``——摘要提示词要求
输出纯文本，强制 JSON 会让模型返回无法解析的内容。

摘要文本自带「（已压缩 N 条早期消息）」前缀，这个 N 就是窗口起点（边界同源）：
读摘要的人（以及下一轮的上下文组装）不需要另存字段就能知道摘要覆盖到哪里。
"""

from __future__ import annotations

import logging
import re

from app.config import Settings
from app.llm.base import ChatLLM, LLMError
from app.services.context import (
    clip_long_message,
    compress_old_assistant,
    first_sentence,
    summary_cut,
)

logger = logging.getLogger(__name__)

# sessions.summary 列长度上限（models.py）
SUMMARY_MAX_CHARS = 1000
# 模型摘要正文上限（PRD 8.3.1：≤300 字）
SUMMARY_BODY_MAX_CHARS = 300

_COVERED_RE = re.compile(r"^（已压缩 (\d+) 条早期消息）")

SUMMARY_PROMPT = (
    "你是课堂对话记录压缩器。请把下面的对话压缩成不超过300字的摘要，"
    "保留：学生当前在做的题目、已确认的正确尝试、仍存在的卡点、"
    "系统已经给过的引导方向。不要添加任何新的解题建议，只做压缩。"
    "直接输出摘要正文，不要输出 JSON、标题、条数或任何解释。"
)


def summary_coverage(summary: str | None) -> int:
    """摘要已覆盖的消息条数；没有摘要或旧格式（无前缀）时返回 0。

    旧格式返回 0 是保守选择：窗口从 0 开始，只是多带一段原文，不会丢历史。
    下一轮摘要会把它改写成带前缀的新格式。
    """
    if not summary:
        return 0
    match = _COVERED_RE.match(summary)
    if not match:
        return 0
    try:
        return int(match.group(1))
    except ValueError:  # pragma: no cover - 正则已限定为数字
        return 0


def summary_body(summary: str | None) -> str:
    if not summary:
        return ""
    return _COVERED_RE.sub("", summary).strip()


def format_summary(covered: int, body: str) -> str:
    body = body.strip()
    text = f"（已压缩 {covered} 条早期消息）{body}" if body else f"（已压缩 {covered} 条早期消息）"
    return text[:SUMMARY_MAX_CHARS]


def _render(history: list[dict[str, str]]) -> str:
    return "\n".join(
        f"{'学生' if m['role'] == 'user' else '助手'}：{m['content']}" for m in history
    )


def _chars(messages: list[dict[str, str]]) -> int:
    return sum(len(m["content"]) for m in messages)


def _clip_tail(text: str, limit: int) -> str:
    """超长时保留尾部——摘要最重要的是"最近发生了什么"。"""
    return text if len(text) <= limit else "…" + text[-(limit - 1) :]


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
            lines.append(f"助手：{first_sentence(content)}")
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
    """需要时返回新摘要；不需要或失败时保持原样。永不抛异常。

    触发条件（PRD 8.3.2 步 4）：
    1. 窗口之前的历史已超出 ``context_char_budget``；
    2. 新落入窗口之外、可并入摘要的消息 ≥ ``summary_min_new_messages``（去抖）。
    """
    covered = min(summary_coverage(existing_summary), len(history))
    if _chars(history[covered:]) <= settings.context_char_budget:
        return existing_summary

    cut = summary_cut(history, settings)
    if cut <= covered:
        return existing_summary
    if cut - covered < settings.summary_min_new_messages:
        return existing_summary

    # 摘要输入同样受预算约束：超长时先把旧助手消息压成首句（步 3）。
    head = [
        {"role": m["role"], "content": clip_long_message(m["content"])}
        for m in history[:cut]
    ]
    if _chars(head) > settings.context_char_budget:
        head = compress_old_assistant(head, settings.context_char_budget)

    payload = (
        f"已有摘要：{summary_body(existing_summary)}\n\n" if existing_summary else ""
    ) + _render(head)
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
        return format_summary(cut, extractive_summary(summary_body(existing_summary), head))

    text = text.strip()
    if not text:
        logger.warning("summary returned empty, fallback to extractive")
        return format_summary(cut, extractive_summary(summary_body(existing_summary), head))
    return format_summary(cut, text[:SUMMARY_BODY_MAX_CHARS])
