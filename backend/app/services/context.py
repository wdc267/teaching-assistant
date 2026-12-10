"""上下文组装（PRD 8.3）：四步压缩管线中的前三步。

排列顺序对缓存友好：稳定前缀（system / 任务）在前，易变内容（历史 / 本轮）在后，
让判定调用与生成调用共享同一段前缀，命中供应商的自动前缀缓存。

四步管线（PRD 8.3.2）：
  1. 单条长消息裁剪           —— 确定性，零成本
  2. 按字符预算装填窗口边界   —— 确定性，零成本
  3. 旧助手消息压成首句       —— 确定性，零成本
  4. 模型摘要                 —— 在 summary.py，是唯一会失败、需要兜底的一步

**边界同源**（8.3.3）：窗口的起点就是摘要已经覆盖到的条数，两者是同一个值，
不存在两处独立硬编码。因此不会出现"中间一段既不在摘要里也不在原文里"的静默丢史。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.config import Settings
from app.services.injection import sanitize, wrap_student_message

# 步 1：单条消息的硬上限。超过则保留头尾，中间以标记代替。
MAX_SINGLE_MESSAGE_CHARS = 1200
_TRUNCATE_HEAD_CHARS = 600
_TRUNCATE_TAIL_CHARS = 600
TRUNCATED_MARK = "（已截断，完整内容已存档）"

# 「本会话最初的问题」固定保留长度（PRD 8.3.1）
FIRST_QUESTION_MAX_CHARS = 200

# 摘要目标边界取预算的 60%：触发阈值（100%）与目标值（60%）分离，
# 压缩之后留出 40% 的空间，避免下一轮立刻又超预算、每轮都调摘要模型。
SUMMARY_TARGET_RATIO = 0.6

# 压首句时，最近这么多条助手消息保持原样
KEEP_RECENT_ASSISTANT = 4

_SENTENCE_END = "。！？!?\n"
_ASSISTANT_FALLBACK_CHARS = 40
COMPRESSED_MARK = "（已压缩）"


def _chars(messages: list[dict[str, str]]) -> int:
    return sum(len(m["content"]) for m in messages)


def clip_long_message(content: str) -> str:
    """步 1：单条长消息裁剪，避免一段 3000 字代码挤掉其余历史。"""
    if len(content) <= MAX_SINGLE_MESSAGE_CHARS:
        return content
    head = content[:_TRUNCATE_HEAD_CHARS]
    tail = content[-_TRUNCATE_TAIL_CHARS:]
    return f"{head}{TRUNCATED_MARK}{tail}"


def first_sentence(text: str) -> str:
    """取首句；没有句末标点时退化为前 N 字。"""
    for i, ch in enumerate(text):
        if ch in _SENTENCE_END:
            return text[: i + 1].strip()
    return text[:_ASSISTANT_FALLBACK_CHARS]


def fit_start(messages: list[dict[str, str]], budget: int, keep_min: int) -> int:
    """步 2：从新到旧按字符预算装填，返回窗口起点下标。

    ``keep_min`` 是保底条数：预算再紧也至少保留这么多条最近消息。
    """
    keep_min = max(0, keep_min)
    total = 0
    start = len(messages)
    for i in range(len(messages) - 1, -1, -1):
        kept = len(messages) - i
        if kept > keep_min and total + len(messages[i]["content"]) > budget:
            break
        total += len(messages[i]["content"])
        start = i
    return start


def summary_cut(history: list[dict[str, str]], settings: Settings) -> int:
    """下一次摘要应该覆盖到哪一条（目标值，比触发边界更靠前，留出余量）。"""
    budget = int(settings.context_char_budget * SUMMARY_TARGET_RATIO)
    return fit_start(history, budget, settings.context_keep_min_messages)


def compress_old_assistant(
    messages: list[dict[str, str]],
    budget: int,
    keep_newest: int = KEEP_RECENT_ASSISTANT,
) -> list[dict[str, str]]:
    """步 3：超预算时，把较旧的助手消息压成首句，直到接近预算。

    学生的话一字不改——学生原话是最难重建的信息；助手回复的骨架通常足够。
    """
    out = [dict(m) for m in messages]
    total = _chars(out)
    if total <= budget:
        return out
    oldest = max(0, len(out) - keep_newest)
    for i in range(oldest):
        if total <= budget:
            break
        if out[i]["role"] != "assistant":
            continue
        short = first_sentence(out[i]["content"]) + COMPRESSED_MARK
        if len(short) < len(out[i]["content"]):
            total -= len(out[i]["content"]) - len(short)
            out[i] = {"role": "assistant", "content": short}
    return out


@dataclass(frozen=True, slots=True)
class Context:
    """这一轮实际发给模型的窗口，以及它在完整历史里的起点。

    ``start`` 同时是摘要已覆盖的条数：摘要覆盖 ``history[:start]``，
    窗口覆盖 ``history[start:]``，两者首尾相接（PRD 8.3.3 边界同源）。
    """

    window: list[dict[str, str]]
    start: int
    compressed: bool = False


def build_context(
    history: list[dict[str, str]],
    settings: Settings,
    *,
    covered: int = 0,
) -> Context:
    """组装这一轮的历史窗口。

    ``covered`` 由会话摘要自带的「（已压缩 N 条早期消息）」解析得到。
    窗口必须从 ``covered`` 开始：若从更靠后的位置开始，中间那段既不在摘要里
    也不在原文里；若从更靠前的开始，则会与摘要重复注入。两者都不做。
    """
    covered = max(0, min(covered, len(history)))
    window = [
        {"role": m["role"], "content": clip_long_message(m["content"])}
        for m in history[covered:]
    ]
    compressed = False
    if _chars(window) > settings.context_char_budget:
        window = compress_old_assistant(window, settings.context_char_budget)
        compressed = True
    return Context(window=window, start=covered, compressed=compressed)


def first_user_message(history: list[dict[str, str]]) -> str:
    """会话第一条学生消息；摘要与窗口都动不到它（PRD 8.3.1）。"""
    for m in history:
        if m["role"] == "user":
            # 与最近对话同源清洗：首问也可能带着伪造的分隔符
            text = " ".join(sanitize(m["content"]).split())
            return text[:FIRST_QUESTION_MAX_CHARS]
    return ""


def render_history(history: list[dict[str, str]]) -> str:
    if not history:
        return "（无）"
    lines = []
    for m in history:
        who = "学生" if m["role"] == "user" else "助手"
        # 历史里的学生原文也要清洗：早先的消息可能带着伪造的分隔符
        content = sanitize(m["content"]) if m["role"] == "user" else m["content"]
        lines.append(f"{who}：{content}")
    return "\n".join(lines)


def build_agent_messages(
    *,
    system_prompt: str,
    task: str,
    state: str,
    core_confusion: str,
    first_question: str,
    summary: str | None,
    history: list[dict[str, str]],
    message: str,
    task_card: str = "",
    profile: str = "",
    references: str = "",
) -> list[dict[str, str]]:
    parts = [
        f"当前任务：{task or '（学生尚未说明具体题目）'}",
        f"当前状态：{state}",
        f"核心困惑：{core_confusion or '（暂无）'}",
        f"本会话最初的问题：{first_question or '（本轮即为第一问）'}",
    ]
    # 长期画像只在会话首个教学轮由编排层传入；任务卡每轮都有（可能为空）
    if profile:
        parts.append(profile)
    if summary:
        parts.append(f"会话摘要：{summary}")
    if task_card:
        parts.append(f"任务卡：\n{task_card}")
    parts.append(f"最近对话：\n{render_history(history)}")
    if references:
        parts.append(
            "教材参考（仅用于理解概念，不得逐字复述，不得提及书名或页码）：\n"
            + references
        )
    parts.append(wrap_student_message(message))

    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": "\n".join(parts)},
    ]


def make_title(first_message: str) -> str:
    text = " ".join(first_message.split())
    text = text.strip()
    return text[:20] if text else "新的对话"
