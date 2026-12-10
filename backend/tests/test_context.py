from __future__ import annotations

from app.config import Settings
from app.services.context import (
    COMPRESSED_MARK,
    FIRST_QUESTION_MAX_CHARS,
    MAX_SINGLE_MESSAGE_CHARS,
    TRUNCATED_MARK,
    build_agent_messages,
    build_context,
    clip_long_message,
    compress_old_assistant,
    first_user_message,
    fit_start,
    summary_cut,
)


def _settings(**overrides) -> Settings:
    base = dict(
        context_char_budget=100,
        context_keep_min_messages=2,
        summary_min_new_messages=2,
    )
    base.update(overrides)
    return Settings(**base)


def _history(n: int, content: str = "0123456789") -> list[dict[str, str]]:
    return [
        {"role": "user" if i % 2 == 0 else "assistant", "content": content}
        for i in range(n)
    ]


def test_clip_long_message_keeps_head_and_tail():
    text = "头" * 3000 + "尾" * 3000
    clipped = clip_long_message(text)
    assert clipped.startswith("头" * 600)
    assert clipped.endswith("尾" * 600)
    assert TRUNCATED_MARK in clipped
    assert len(clipped) < len(text)
    # 恰好不超限时不裁剪
    assert clip_long_message("x" * MAX_SINGLE_MESSAGE_CHARS) == "x" * MAX_SINGLE_MESSAGE_CHARS


def test_long_message_does_not_evict_other_history():
    """A34：一条 3000 字消息不能把其余历史挤掉（旧实现按条数切会挤掉）。"""
    long_text = "代码" * 1500
    history = _history(9, content="短消息" * 3)
    history.insert(4, {"role": "user", "content": long_text})

    ctx = build_context(history, _settings(context_char_budget=10000), covered=0)

    assert len(ctx.window) == len(history)
    assert ctx.window[0]["content"] == "短消息" * 3
    assert ctx.window[-1]["content"] == "短消息" * 3
    assert TRUNCATED_MARK in ctx.window[4]["content"]


def test_build_context_window_starts_at_covered():
    history = _history(12)
    ctx = build_context(history, _settings(), covered=5)
    assert ctx.start == 5
    assert ctx.window == history[5:]


def test_build_context_clamps_covered():
    history = _history(3)
    assert build_context(history, _settings(), covered=99).window == []
    assert build_context(history, _settings(), covered=99).start == 3
    assert build_context(history, _settings(), covered=-1).start == 0


def test_summary_and_window_leave_no_gap():
    """A22：摘要覆盖 history[:start]，窗口覆盖 history[start:]，首尾相接。"""
    history = _history(30)
    ctx = build_context(history, _settings(context_char_budget=5000), covered=8)

    covered_by_summary = [m["content"] for m in history[: ctx.start]]
    covered_by_window = [m["content"] for m in ctx.window]
    assert len(covered_by_summary) + len(covered_by_window) == len(history)
    assert [m["content"] for m in history] == covered_by_summary + covered_by_window


def test_fit_start_respects_budget():
    # 每条 10 字、预算 100：正好装 10 条，起点 10
    assert fit_start(_history(20), budget=100, keep_min=2) == 10


def test_fit_start_keeps_min_floor():
    # 预算再小也至少保留保底条数
    assert fit_start(_history(20), budget=5, keep_min=3) == 17


def test_summary_cut_is_ahead_of_trigger_boundary():
    """触发阈值 ≠ 目标值：摘要截止位置比预算边界更靠前，留出余量。"""
    history = _history(20)
    settings = _settings()
    trigger = fit_start(history, settings.context_char_budget,
                        settings.context_keep_min_messages)
    # 下标越大 = 摘要覆盖越多；目标值比触发边界覆盖更多，窗口只留 60% 预算
    assert summary_cut(history, settings) > trigger


def test_build_context_compresses_over_budget():
    history = _history(6, content="先看输入。这里还有很多细节说明。")
    ctx = build_context(history, _settings(context_char_budget=40), covered=0)
    assert ctx.compressed is True
    assert sum(len(m["content"]) for m in ctx.window) < sum(
        len(m["content"]) for m in history
    )


def test_compress_old_assistant_only_touches_old_assistant():
    history = [
        {"role": "user", "content": "学生原话不能被压。"},
        {"role": "assistant", "content": "先看输入。后面还有很多解释。"},
        {"role": "assistant", "content": "再检查循环。后面还有很多解释。"},
        {"role": "assistant", "content": "最新一。后面还有很多解释。"},
        {"role": "assistant", "content": "最新二。后面还有很多解释。"},
        {"role": "assistant", "content": "最新三。后面还有很多解释。"},
        {"role": "assistant", "content": "最新四。后面还有很多解释。"},
    ]
    out = compress_old_assistant(history, budget=1, keep_newest=4)

    assert out[0]["content"] == "学生原话不能被压。"
    assert out[1]["content"].endswith(COMPRESSED_MARK)
    assert out[2]["content"].endswith(COMPRESSED_MARK)
    # 最近 keep_newest 条助手消息保持原样
    for i in range(3, 7):
        assert out[i]["content"] == history[i]["content"]


def test_first_user_message_skips_assistant_and_clamps():
    history = [
        {"role": "assistant", "content": "系统开场"},
        {"role": "user", "content": "  我想问   \n for 循环怎么用？  "},
        {"role": "user", "content": "第二轮"},
    ]
    assert first_user_message(history) == "我想问 for 循环怎么用？"
    assert len(first_user_message([
        {"role": "user", "content": "问" * 500},
    ])) == FIRST_QUESTION_MAX_CHARS
    assert first_user_message([]) == ""


def test_build_agent_messages_includes_first_question_and_summary():
    messages = build_agent_messages(
        system_prompt="prompt",
        task="两数之和",
        state="GUIDE",
        core_confusion="边界条件",
        first_question="我最初问的是循环",
        summary="（已压缩 4 条早期消息）学生已会写循环",
        history=[{"role": "user", "content": "最近一句"}],
        message="本轮消息",
    )
    assert messages[0] == {"role": "system", "content": "prompt"}
    body = messages[1]["content"]
    assert "本会话最初的问题：我最初问的是循环" in body
    assert "会话摘要：（已压缩 4 条早期消息）学生已会写循环" in body
    assert "学生本轮消息：\n<<<STUDENT_MESSAGE\n本轮消息\nSTUDENT_MESSAGE>>>" in body
    assert body.index("会话摘要") < body.index("最近对话") < body.index("学生本轮消息")


def test_build_agent_messages_omits_empty_summary():
    messages = build_agent_messages(
        system_prompt="prompt", task="", state="GUIDE", core_confusion="",
        first_question="", summary=None, history=[], message="第一条",
    )
    body = messages[1]["content"]
    assert "会话摘要" not in body
    assert "本会话最初的问题：（本轮即为第一问）" in body
    assert "最近对话：\n（无）" in body
