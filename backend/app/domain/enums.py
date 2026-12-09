from __future__ import annotations

from enum import StrEnum


class Intent(StrEnum):
    """调度智能体对一条学生消息的意图分类（PRD 6.2）。"""

    ANSWER = "answer"
    QUESTION = "question"
    OFFTOPIC = "offtopic"
    PLEA_FOR_ANSWER = "plea_for_answer"
    NEW_TASK = "new_task"


class Verdict(StrEnum):
    """仅 intent == ANSWER 时有意义（PRD 6.3）。"""

    CORRECT = "correct"
    INCORRECT = "incorrect"
    UNCERTAIN = "uncertain"


class State(StrEnum):
    GUIDE = "guide"
    STRATEGY = "strategy"
    ENCOURAGE = "encourage"


class Owner(StrEnum):
    """本条回复由谁生成（PRD 7.2 的"回复生成者"列）。"""

    GUIDE = "guide"
    STRATEGY = "strategy"
    ENCOURAGE = "encourage"
    FIXED = "fixed"  # 由代码直接返回固定话术，不调用 LLM
