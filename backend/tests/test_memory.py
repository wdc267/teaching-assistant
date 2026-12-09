from __future__ import annotations

import json

from app.services import memory
from app.services.judge import parse


# ---------- 任务卡 ----------
def test_load_card_is_tolerant_of_bad_input():
    assert memory.load_card(None) == memory.empty_card()
    assert memory.load_card("not json") == memory.empty_card()
    assert memory.load_card("[]") == memory.empty_card()
    assert memory.load_card('{"task": 1, "blockers": "x", "confirmed": [1, "a"]}') == {
        **memory.empty_card(),
        "task": "1",
        "confirmed": ["1", "a"],
    }


def test_merge_judge_dedupes_and_caps_items():
    card = memory.merge_judge(memory.empty_card(), task="求 1 到 100 的和", confirmed="知道要初始化")
    card = memory.merge_judge(card, confirmed="知道要初始化")
    assert card["confirmed"] == ["知道要初始化"]

    for i in range(10):
        card = memory.merge_judge(card, blocker=f"卡点{i}")
    assert len(card["blockers"]) == memory.CARD_LIST_CAP
    assert card["blockers"][-1] == "卡点9"
    assert "卡点0" not in card["blockers"]


def test_correct_answer_resolves_latest_blocker():
    card = memory.merge_judge(memory.empty_card(), blocker="卡点1")
    card = memory.merge_judge(card, blocker="卡点2")
    card = memory.merge_judge(card, solved=True)
    assert card["blockers"] == ["卡点1"]
    assert card["confirmed"] == ["已解决：卡点2"]


def test_merge_judge_resets_on_new_task_and_clears_question_when_solved():
    card = memory.merge_judge(
        memory.empty_card(),
        task="旧题",
        blocker="旧卡点",
        student_question="旧疑问？",
    )
    card = memory.merge_judge(card, task="新题", reset=True)
    assert card["task"] == "新题"
    assert card["blockers"] == []
    assert card["open_question"] == ""

    card = memory.merge_judge(card, student_question="新疑问？")
    card = memory.merge_judge(card, solved=True)
    assert card["open_question"] == ""


def test_merge_reply_extracts_hint_and_last_question():
    card = memory.merge_reply(
        memory.empty_card(),
        agent="guide",
        text="先想一想累加变量放在循环前还是循环里？你觉得呢？",
    )
    assert card["given_hints"] == ["先想一想累加变量放在循环前还是循环里？"]
    assert card["open_question"] == "你觉得呢？"

    # 鼓励语与固定话术不更新卡片
    before = json.loads(json.dumps(card))
    assert memory.merge_reply(card, agent="encourage", text="做得好！") == before

    # 单问句回复：问句只进 open_question，不重复进 given_hints
    single = memory.merge_reply(memory.empty_card(), agent="guide", text="你觉得下一步该做什么？")
    assert single["open_question"] == "你觉得下一步该做什么？"
    assert single["given_hints"] == []


def test_render_card_skips_empty_sections():
    assert memory.render_card(memory.empty_card()) == ""
    text = memory.render_card(
        {
            **memory.empty_card(),
            "confirmed": ["知道用循环"],
            "blockers": ["累加变量被重置"],
            "given_hints": ["缩小范围验证"],
            "open_question": "初始化放哪？",
        }
    )
    assert "已确认：知道用循环" in text
    assert "当前疑问：初始化放哪？" in text


# ---------- 长期画像 ----------
def _session(task, messages):
    return {"task": task, "messages": messages}


def test_build_profile_aggregates_errors_topics_and_dependency():
    rows = [
        _session(
            "求 1 到 100 的和",
            [
                {"agent": "guide", "verdict": "incorrect", "core_confusion": "循环边界", "state_after": "guide"},
                {"agent": "strategy", "verdict": "incorrect", "core_confusion": "循环边界", "state_after": "strategy"},
                {"agent": "guide", "verdict": "correct", "core_confusion": "", "state_after": "encourage"},
            ],
        ),
        _session(
            "打印九九乘法表",
            [
                {"agent": "strategy", "verdict": "incorrect", "core_confusion": "变量作用域", "state_after": "strategy"},
            ],
        ),
    ]
    profile = memory.build_profile(rows)
    assert profile["common_errors"] == ["循环边界", "变量作用域"]
    assert profile["completed_topics"] == ["求 1 到 100 的和"]
    assert profile["scaffold_dependency"] == 0.5


def test_build_profile_only_uses_recent_window():
    rows = [
        _session(f"题{i}", [
            {"agent": "guide", "verdict": "incorrect", "core_confusion": f"卡点{i}", "state_after": "guide"},
        ])
        for i in range(memory.PROFILE_SESSION_WINDOW + 1)
    ]
    profile = memory.build_profile(rows)
    assert "卡点20" not in profile["common_errors"]
    assert len(profile["common_errors"]) == memory.PROFILE_TOP_ITEMS


def test_render_profile_is_neutral_and_hides_dependency():
    text = memory.render_profile(
        {
            "common_errors": ["循环边界"],
            "completed_topics": ["求 1 到 100 的和"],
            "scaffold_dependency": 0.91,
        }
    )
    assert "长期背景" in text
    assert "循环边界" in text
    assert "0.91" not in text
    assert "总是" not in text
    assert memory.render_profile({"common_errors": [], "completed_topics": []}) == ""


# ---------- 判定字段 ----------
def test_judge_parse_confirmed_is_optional_and_bounded():
    base = {
        "intent": "answer",
        "verdict": "correct",
        "task": "求和",
        "core_confusion": "",
        "confidence": 0.9,
    }
    assert parse(base).confirmed == ""
    assert parse({**base, "confirmed": "知道要初始化"}).confirmed == "知道要初始化"
    assert len(parse({**base, "confirmed": "长" * 100}).confirmed) == 40
    # 只有答对才接受 confirmed，模型违约时丢弃
    wrong = {**base, "verdict": "incorrect", "confirmed": "不该出现的确认"}
    assert parse(wrong).confirmed == ""
