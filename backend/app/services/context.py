"""上下文组装（PRD 8.3）。

排列顺序对缓存友好：稳定前缀（system / 任务）在前，易变内容（历史 / 本轮）在后，
这样判定调用与生成调用可以共享同一段前缀，命中供应商的自动前缀缓存。
"""

from __future__ import annotations

from app.config import Settings

# 唯一阈值：保留最近这么多条原文，更早的消息由会话摘要承载（PRD 8.3）
SUMMARY_KEEP_RECENT = 20


def recent_window(history: list[dict[str, str]], settings: Settings) -> list[dict[str, str]]:
    return history[-settings.context_window :]


def render_history(history: list[dict[str, str]]) -> str:
    if not history:
        return "（无）"
    lines = []
    for m in history:
        who = "学生" if m["role"] == "user" else "助手"
        lines.append(f"{who}：{m['content']}")
    return "\n".join(lines)


def build_agent_messages(
    *,
    system_prompt: str,
    task: str,
    state: str,
    core_confusion: str,
    summary: str | None,
    history: list[dict[str, str]],
    message: str,
) -> list[dict[str, str]]:
    parts = [
        f"当前任务：{task or '（学生尚未说明具体题目）'}",
        f"当前状态：{state}",
        f"核心困惑：{core_confusion or '（暂无）'}",
    ]
    if summary:
        parts.append(f"会话摘要：{summary}")
    parts.append(f"最近对话：\n{render_history(history)}")
    parts.append(f"学生本轮消息：{message}")

    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": "\n".join(parts)},
    ]


def make_title(first_message: str) -> str:
    text = " ".join(first_message.split())
    text = text.strip()
    return text[:20] if text else "新的对话"
