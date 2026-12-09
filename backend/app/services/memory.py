"""记忆工程（附录 B2.4–B2.6）：任务卡与长期画像的纯函数。

这里没有任何 IO：卡片合并、画像聚合、prompt 渲染都可以直接单测。
持久化在 db/repo.py，编排在 services/chat_service.py。

设计边界：
- 任务卡只保存聚合后的短句，列表有上限，永远可以整段注入；
- 长期画像只按最近 K 个会话聚合统计量，不保留原文（B2.6 的淘汰机制）；
- 画像措辞保持中性，不把内部指标（依赖度）写进 prompt（主文档 10.2）。
"""

from __future__ import annotations

import json
from collections import Counter

from app.services.context import first_sentence

CARD_LIST_CAP = 6
CARD_ITEM_MAX_CHARS = 60
PROFILE_TOP_ITEMS = 3
PROFILE_SESSION_WINDOW = 20

_CARD_LISTS = ("confirmed", "blockers", "given_hints")

# 只渲染有内容的字段；task 已由「当前任务」单独注入，不重复。
_CARD_LABELS = (
    ("confirmed", "已确认"),
    ("blockers", "已知卡点"),
    ("given_hints", "已给引导"),
    ("open_question", "当前疑问"),
)


def empty_card() -> dict:
    return {
        "task": "",
        "confirmed": [],
        "blockers": [],
        "given_hints": [],
        "open_question": "",
    }


def _clean(text: object, limit: int = CARD_ITEM_MAX_CHARS) -> str:
    return " ".join(str(text or "").split())[:limit]


def _append(items: list[str], value: object) -> None:
    text = _clean(value)
    if not text or text in items:
        return
    items.append(text)
    while len(items) > CARD_LIST_CAP:
        items.pop(0)


def load_card(raw: str | None) -> dict:
    """容错解析：非法 JSON / 字段类型不对都退化为空卡，绝不影响主流程。"""
    card = empty_card()
    if not raw:
        return card
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return card
    if not isinstance(data, dict):
        return card

    card["task"] = _clean(data.get("task"))
    for key in _CARD_LISTS:
        values = data.get(key)
        if isinstance(values, list):
            for value in values:
                _append(card[key], value)
    card["open_question"] = _clean(data.get("open_question"))
    return card


def dump_card(card: dict) -> str:
    return json.dumps(card, ensure_ascii=False)


def _copy(card: dict) -> dict:
    return {
        "task": card.get("task", ""),
        "confirmed": list(card.get("confirmed") or []),
        "blockers": list(card.get("blockers") or []),
        "given_hints": list(card.get("given_hints") or []),
        "open_question": card.get("open_question", ""),
    }


def merge_judge(
    card: dict,
    *,
    task: str = "",
    confirmed: str = "",
    blocker: str = "",
    student_question: str = "",
    solved: bool = False,
    reset: bool = False,
) -> dict:
    """把本轮判定并入任务卡，返回新卡（不修改入参）。

    reset：会话首轮或 new_task，清空上一题的列表，避免跨题污染。
    solved：本轮答对，上一轮的「当前疑问」视为已解决。
    """
    card = empty_card() if reset else _copy(card)
    if task:
        card["task"] = _clean(task)
    if confirmed:
        _append(card["confirmed"], confirmed)
    if blocker:
        _append(card["blockers"], blocker)
    if student_question:
        card["open_question"] = _clean(student_question)
    if solved:
        # 答对视为最近一个卡点已被解决：移出 blockers，留一条可追溯的确认。
        # 比让已解决的卡点一直挂在「已知卡点」里更接近真实状态。
        if card["blockers"]:
            resolved = card["blockers"].pop()
            _append(card["confirmed"], f"已解决：{resolved}")
        card["open_question"] = ""
    return card


def _last_question(text: str) -> str:
    best = ""
    start = 0
    for i, ch in enumerate(text):
        if ch in "。！？!?\n":
            segment = text[start : i + 1].strip()
            if segment.endswith(("？", "?")):
                best = segment
            start = i + 1
    tail = text[start:].strip()
    if tail.endswith(("？", "?")):
        best = tail
    return best[:CARD_ITEM_MAX_CHARS]


def merge_reply(card: dict, *, agent: str, text: str) -> dict:
    """从本轮回复里提取「已给引导」与「当前疑问」。

    只有引导/策略回复算引导；固定话术与鼓励语不更新卡片。
    """
    if agent not in ("guide", "strategy") or not text.strip():
        return card
    question = _last_question(text)
    hint = first_sentence(text)
    if question and hint == question:
        # 单问句回复：问句已作为「当前疑问」保存，不再重复塞进引导
        hint = ""
    _append(card["given_hints"], hint)
    if question:
        card["open_question"] = question
    return card


def render_card(card: dict) -> str:
    lines = []
    for key, label in _CARD_LABELS:
        value = card.get(key)
        if key == "open_question":
            if value:
                lines.append(f"{label}：{value}")
        elif value:
            lines.append(f"{label}：" + "；".join(value))
    return "\n".join(lines)


def build_profile(session_rows: list[dict]) -> dict:
    """按最近 K 个会话聚合长期画像（B2.5/B2.6）。

    ``session_rows`` 来自 repo.profile_rows：每个会话只有 task 与判定摘要字段。
    """
    errors: Counter[str] = Counter()
    topics: list[str] = []
    strategy = 0
    assistant = 0

    for session in session_rows[:PROFILE_SESSION_WINDOW]:
        topic = _clean(session.get("task"))
        completed = False
        for message in session.get("messages", []):
            if message.get("state_after") == "encourage":
                completed = True
            agent = message.get("agent")
            if agent in ("guide", "strategy", "encourage"):
                assistant += 1
                if agent == "strategy":
                    strategy += 1
            if message.get("verdict") == "incorrect":
                blocker = _clean(message.get("core_confusion"))
                if blocker:
                    errors[blocker] += 1
        if completed and topic and topic not in topics:
            topics.append(topic)

    return {
        "common_errors": [item for item, _ in errors.most_common(PROFILE_TOP_ITEMS)],
        "completed_topics": topics[:PROFILE_TOP_ITEMS],
        "scaffold_dependency": round(strategy / assistant, 2) if assistant else 0.0,
    }


def render_profile(profile: dict | None) -> str:
    """中性措辞注入。依赖度只入库，不写进 prompt，避免给学生贴标签。"""
    if not profile:
        return ""
    lines = []
    errors = profile.get("common_errors") or []
    topics = profile.get("completed_topics") or []
    if errors:
        lines.append("常见卡点：" + "；".join(errors))
    if topics:
        lines.append("已完成题型：" + "；".join(topics))
    if not lines:
        return ""
    return (
        "长期背景（仅供你选择引导角度，不要向学生提及，也不要直接复述）：\n"
        + "\n".join(lines)
    )
