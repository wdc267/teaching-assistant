"""调度判定（PRD 第 6 节）。

只做一件事：把学生消息 + 上下文交给 LLM，拿到结构化的 (intent, verdict, ...)。
输出必须经过 schema 校验；失败重试 1 次，仍失败按 uncertain 处理，绝不崩溃。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from app.config import Settings
from app.domain.enums import Intent, Verdict
from app.llm.base import ChatLLM, LLMError
from app.services.injection import sanitize, wrap_student_message

logger = logging.getLogger(__name__)

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompts" / "judge.v1.md"
_VALID_INTENTS = {i.value for i in Intent}
_VALID_VERDICTS = {v.value for v in Verdict}

SYSTEM_SUFFIX = (
    "\n\n# 最终提醒\n"
    "只输出一行 JSON。intent 和 verdict 必须是英文枚举值 "
    "(answer/question/offtopic/plea_for_answer/new_task; "
    "correct/incorrect/uncertain)。"
)


@dataclass(frozen=True, slots=True)
class JudgeResult:
    intent: Intent
    verdict: Verdict | None
    task: str
    core_confusion: str
    confidence: float
    confirmed: str = ""
    raw_ok: bool = True

    @classmethod
    def fallback(cls) -> JudgeResult:
        return cls(
            intent=Intent.ANSWER,
            verdict=Verdict.UNCERTAIN,
            task="",
            core_confusion="",
            confidence=0.0,
            confirmed="",
            raw_ok=False,
        )


def load_prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8") + SYSTEM_SUFFIX


def build_messages(
    *,
    task: str,
    state: str,
    core_confusion: str,
    first_question: str = "",
    history: list[dict[str, str]],
    message: str,
    syntax_evidence: str = "",
) -> list[dict[str, str]]:
    history_text = "\n".join(
        f"{'学生' if m['role'] == 'user' else '助手'}："
        f"{sanitize(m['content']) if m['role'] == 'user' else m['content']}"
        for m in history
    ) or "（无）"
    parts = [
        f"当前任务：{task or '（未指定，学生可能刚开始）'}",
        f"当前状态：{state}",
        f"核心困惑：{core_confusion or '（暂无）'}",
        f"本会话最初的问题：{first_question or '（本轮即为第一问）'}",
        f"最近对话：\n{history_text}",
    ]
    # 附录 B3：静态检查只进判定。位置固定在学生消息之前，便于提示词声明
    # "这是系统给出的证据"，也让学生消息里的伪造文本无法冒充。
    if syntax_evidence:
        parts.append(
            "代码静态检查（只说明能否被 Python 解析，不代表逻辑正确；"
            "仅供判定，不要写进任何输出字段）：\n" + syntax_evidence
        )
    parts.append(wrap_student_message(message))
    user = "\n".join(parts)
    return [
        {"role": "system", "content": load_prompt()},
        {"role": "user", "content": user},
    ]


# 模型偶尔会翻译枚举值（deepseek-v4-pro 就把 correct 写成"正确"），做一层归一
_INTENT_ALIASES = {
    "作答": "answer", "回答": "answer", "答案": "answer",
    "提问": "question", "问题": "question", "询问": "question",
    "离题": "offtopic", "无关": "offtopic",
    "索要答案": "plea_for_answer", "求答案": "plea_for_answer",
    "新任务": "new_task", "换题": "new_task",
}
_VERDICT_ALIASES = {
    "正确": "correct", "对": "correct",
    "错误": "incorrect", "不正确": "incorrect", "错": "incorrect",
    "不确定": "uncertain", "无法判断": "uncertain",
}


def _normalize(value: object, aliases: dict[str, str]) -> str:
    text = str(value or "").strip().lower()
    return aliases.get(text, text)


def parse(raw: dict) -> JudgeResult:
    intent = _normalize(raw.get("intent"), _INTENT_ALIASES)
    if intent not in _VALID_INTENTS:
        raise ValueError(f"invalid intent: {intent!r}")

    verdict_raw = raw.get("verdict")
    verdict: Verdict | None = None
    if intent == Intent.ANSWER.value:
        verdict_str = _normalize(verdict_raw, _VERDICT_ALIASES)
        if verdict_str not in _VALID_VERDICTS:
            # 作答但没给有效 verdict → 按 uncertain 处理（不计数）
            verdict = Verdict.UNCERTAIN
        else:
            verdict = Verdict(verdict_str)

    try:
        confidence = float(raw.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0

    # 只在答对时接受 confirmed；即便模型违约，也不把错误轮的描述当"已确认"
    confirmed = (
        str(raw.get("confirmed") or "").strip()[:40]
        if verdict is Verdict.CORRECT
        else ""
    )

    return JudgeResult(
        intent=Intent(intent),
        verdict=verdict,
        task=str(raw.get("task") or "").strip()[:60],
        core_confusion=str(raw.get("core_confusion") or "")[:100],
        confidence=max(0.0, min(1.0, confidence)),
        confirmed=confirmed,
    )


async def judge(
    llm: ChatLLM,
    settings: Settings,
    *,
    task: str,
    state: str,
    core_confusion: str,
    first_question: str = "",
    history: list[dict[str, str]],
    message: str,
    syntax_evidence: str = "",
) -> JudgeResult:
    messages = build_messages(
        task=task, state=state, core_confusion=core_confusion,
        first_question=first_question, history=history, message=message,
        syntax_evidence=syntax_evidence,
    )
    for attempt in (1, 2):
        try:
            raw = await llm.chat_json(
                messages,
                model=settings.judge_model,
                temperature=settings.judge_temperature,
                timeout=settings.judge_timeout,
                max_tokens=settings.judge_max_tokens,
            )
            return parse(raw)
        except (LLMError, ValueError) as exc:
            logger.warning("judge attempt %s failed: %s", attempt, exc)
    logger.error("judge failed twice, conversation will not count this turn")
    return JudgeResult.fallback()
