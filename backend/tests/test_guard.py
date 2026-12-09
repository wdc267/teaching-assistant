from __future__ import annotations

import pytest

from app.services.guard import check, is_safe


@pytest.mark.parametrize("text", [
    "你觉得第一步应该做什么？",
    "你现在卡在哪一步了？你觉得自己的思路哪里有问题？",
    "解决这个问题的通用逻辑是：第一步先想清楚要做什么，第二步再考虑怎么做。",
    "你这次先检查了边界条件，这个习惯很好。继续往下推进吧。",
    "你有没有考虑过某些情况？这个条件会对结果产生什么影响？",
    "我们分两步排查问题：先检查输入部分，再检查输出部分。先说说你的想法？",
])
def test_safe_teaching_text(text: str):
    assert is_safe(text), check(text)


@pytest.mark.parametrize("text", [
    "```python\nprint(1)\n```",
    "你可以写 print(x) 试试",
    "用 range(10) 循环一下",
    "答案是 42",
    "正确答案应该是 8",
    "结果为：3",
    "for i in range(10):",
    "x = 5",
    "if a == b:",
])
def test_leak_detected(text: str):
    hit, rule = check(text)
    assert hit, f"not detected: {text!r}"
    assert rule


@pytest.mark.parametrize("text", [
    # LLM 输出 markdown 列表的续行必然带缩进，不能当成代码
    "1. 先想清楚输入格式\n   再看输出要求",
    "1. **结果从哪里起步**：\n   - 第一次循环之前\n   - 每一轮之后",
    "2. 把范围缩小\n   （比如 1 到 3）",
    "你有没有考虑过 s 一开始是空的这种情况？",
    "先确认输入是什么格式，再想清楚每一步需要什么数据，最后检查输出是否符合题目要求。",
])
def test_markdown_indent_is_not_code(text: str):
    assert is_safe(text), check(text)


@pytest.mark.parametrize("text", [
    "s += i",
    "n -= 1",
    "x *= 2",
    "sum_value = 0",
    "import math",
    "def solve():",
    "return s",
    "结果等于 5050",
])
def test_more_code_features(text: str):
    assert check(text)[0], f"not detected: {text!r}"
