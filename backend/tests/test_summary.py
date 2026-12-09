from __future__ import annotations

from app.config import Settings
from app.llm.base import LLMError
from app.services.summary import (
    SUMMARY_MAX_CHARS,
    extractive_summary,
    format_summary,
    maybe_summarize,
    summary_body,
    summary_coverage,
)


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


def _settings(**overrides) -> Settings:
    base = dict(
        context_char_budget=100,
        context_keep_min_messages=2,
        summary_min_new_messages=2,
    )
    base.update(overrides)
    return Settings(**base)


def _history(n: int) -> list[dict[str, str]]:
    """每条 10 个字，便于按预算推算边界。"""
    out = []
    for i in range(n):
        role = "user" if i % 2 == 0 else "assistant"
        out.append({"role": role, "content": f"{i:03d}" + "字" * 7})
    return out


async def test_under_budget_never_calls_model():
    llm = TextLLM()
    got = await maybe_summarize(
        llm, _settings(), history=_history(5), existing_summary="旧摘要"
    )
    assert got == "旧摘要"
    assert llm.calls == 0


async def test_summary_uses_text_channel_and_marks_coverage():
    """B1.1：摘要走纯文本通道；前缀记录已压缩条数（边界同源）。"""
    llm = TextLLM(replies=["学生正用循环累加，卡在变量初始化。"])
    got = await maybe_summarize(
        llm, _settings(), history=_history(20), existing_summary=None
    )
    assert got == "（已压缩 14 条早期消息）学生正用循环累加，卡在变量初始化。"
    assert llm.calls == 1


async def test_summary_debounces_when_few_new_messages():
    """A21：新增历史不足 summary_min_new_messages 时不重算，避免每轮一次模型调用。"""
    llm = TextLLM(replies=["不该出现"])
    existing = format_summary(10, "旧摘要正文")
    got = await maybe_summarize(
        llm, _settings(summary_min_new_messages=8), history=_history(20),
        existing_summary=existing,
    )
    assert got == existing
    assert llm.calls == 0


async def test_summary_failure_falls_back_to_extractive():
    """模型失败时用抽取式压缩兜底，绝不返回 None 丢历史。"""
    llm = TextLLM(fail=True)
    got = await maybe_summarize(
        llm, _settings(), history=_history(20), existing_summary=None
    )
    assert got
    assert got.startswith("（已压缩 14 条早期消息）")
    assert "学生：000" in got
    assert llm.calls == 1


async def test_empty_model_output_falls_back_to_extractive():
    llm = TextLLM(replies=["   "])
    got = await maybe_summarize(
        llm, _settings(), history=_history(20), existing_summary=None
    )
    assert got and "学生：" in got


def test_coverage_marker_roundtrip():
    text = format_summary(37, "正文")
    assert summary_coverage(text) == 37
    assert summary_body(text) == "正文"
    # 旧格式（无前缀）视为 0：窗口会多带一段原文，但不会丢历史
    assert summary_coverage("旧摘要") == 0
    assert summary_coverage(None) == 0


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
