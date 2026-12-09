from __future__ import annotations

from app.config import Settings
from app.services.context import SUMMARY_KEEP_RECENT
from app.services.summary import (
    SUMMARY_MAX_CHARS,
    extractive_summary,
    maybe_summarize,
)
from app.llm.base import LLMError


class TextLLM:
    def __init__(self, replies: list[str] | None = None, fail: bool = False):
        self.replies = replies or []
        self.fail = fail
        self.calls = 0

    async def chat_text(self, messages, *, model, temperature=0.0, timeout=15.0,
                        max_tokens=None) -> str:
        self.calls += 1
        if self.fail:
            raise LLMError("summary down")
        return self.replies.pop(0) if self.replies else "摘要正文"


def _history(n: int) -> list[dict[str, str]]:
    out = []
    for i in range(n):
        role = "user" if i % 2 == 0 else "assistant"
        out.append({"role": role, "content": f"第{i}条消息"})
    return out


def _settings() -> Settings:
    return Settings()


async def test_short_history_keeps_existing_summary():
    llm = TextLLM()
    got = await maybe_summarize(
        llm, _settings(), history=_history(SUMMARY_KEEP_RECENT), existing_summary="旧摘要"
    )
    assert got == "旧摘要"
    assert llm.calls == 0


async def test_summary_uses_text_channel():
    """B1.1：摘要必须走纯文本通道，返回的正文被采用。"""
    llm = TextLLM(replies=["学生正用循环累加，卡在变量初始化。"])
    got = await maybe_summarize(
        llm, _settings(), history=_history(SUMMARY_KEEP_RECENT + 2), existing_summary=None
    )
    assert got == "学生正用循环累加，卡在变量初始化。"
    assert llm.calls == 1


async def test_summary_failure_falls_back_to_extractive():
    """模型失败时用抽取式压缩兜底，绝不返回 None 丢历史。"""
    llm = TextLLM(fail=True)
    got = await maybe_summarize(
        llm, _settings(), history=_history(SUMMARY_KEEP_RECENT + 4), existing_summary=None
    )
    assert got
    assert "学生：第0条消息" in got
    assert llm.calls == 1


async def test_empty_model_output_falls_back_to_extractive():
    llm = TextLLM(replies=["   "])
    got = await maybe_summarize(
        llm, _settings(), history=_history(SUMMARY_KEEP_RECENT + 2), existing_summary=None
    )
    assert got and "学生：" in got


def test_extractive_summary_is_bounded_and_keeps_latest():
    head = [
        {"role": "user", "content": "很长的学生消息" * 50},
        {"role": "assistant", "content": "助手回复。第二句不该出现。"},
    ]
    text = extractive_summary("已有内容", head)
    assert len(text) <= SUMMARY_MAX_CHARS
    assert "助手回复。" in text  # 尾部（较新）优先保留


def test_extractive_summary_keeps_assistant_first_sentence():
    head = [{"role": "assistant", "content": "先看输入部分。然后看循环。"}]
    text = extractive_summary(None, head)
    assert "先看输入部分。" in text
    assert "然后看循环" not in text
