from __future__ import annotations

import pytest

from app.domain.enums import Intent, Owner, State, Verdict
from app.domain.state_machine import DecisionInput, transition

W, C = 2, 3  # 默认阈值


def run(state: State, wrong: int, correct: int, intent: Intent, verdict: Verdict | None = None):
    return transition(
        DecisionInput(
            state=state, wrong_streak=wrong, correct_streak=correct,
            intent=intent, verdict=verdict,
        ),
        wrong_threshold=W, correct_threshold=C,
    )


# ---------- 规则 #1 / #2：引导态答错 ----------
def test_a3_first_wrong_stays_guide():
    d = run(State.GUIDE, 0, 0, Intent.ANSWER, Verdict.INCORRECT)
    assert (d.state, d.wrong_streak, d.correct_streak) == (State.GUIDE, 1, 0)
    assert d.owner is Owner.GUIDE


def test_a4_second_wrong_escalates_to_strategy():
    d = run(State.GUIDE, 1, 0, Intent.ANSWER, Verdict.INCORRECT)
    assert (d.state, d.wrong_streak) == (State.STRATEGY, 2)
    assert d.owner is Owner.STRATEGY
    assert d.state_changed is True


# ---------- 规则 #5：策略态持续答错不退出 ----------
@pytest.mark.parametrize("wrong", [2, 3, 5, 10])
def test_a5_strategy_stays_on_repeated_wrong(wrong: int):
    d = run(State.STRATEGY, wrong, 0, Intent.ANSWER, Verdict.INCORRECT)
    assert d.state is State.STRATEGY
    assert d.wrong_streak == wrong + 1
    assert d.owner is Owner.STRATEGY


# ---------- 规则 #3 / #6：答对清零并降回引导 ----------
@pytest.mark.parametrize("state,wrong", [(State.GUIDE, 1), (State.STRATEGY, 4)])
def test_a6_correct_clears_wrong_and_returns_to_guide(state: State, wrong: int):
    d = run(state, wrong, 0, Intent.ANSWER, Verdict.CORRECT)
    assert d.state is State.GUIDE
    assert d.wrong_streak == 0
    assert d.correct_streak == 1
    assert d.owner is Owner.GUIDE


def test_no_reflection_stage_on_task_done():
    """本系统不设独立反思环节：完成任务也按普通答对处理。"""
    d = run(State.STRATEGY, 3, 0, Intent.ANSWER, Verdict.CORRECT)
    assert d.state is State.GUIDE
    assert not hasattr(d, "mode")


# ---------- 规则 #4 / #7：连续答对三次进入鼓励态 ----------
def test_a7_three_correct_enters_encourage():
    d = run(State.GUIDE, 0, 2, Intent.ANSWER, Verdict.CORRECT)
    assert d.state is State.ENCOURAGE
    assert d.owner is Owner.ENCOURAGE
    assert d.correct_streak == 3


def test_strategy_third_correct_also_enters_encourage():
    """从策略态第三次答对同样进入鼓励态（规则 #7）。"""
    d = run(State.STRATEGY, 4, 2, Intent.ANSWER, Verdict.CORRECT)
    assert (d.state, d.wrong_streak, d.correct_streak) == (State.ENCOURAGE, 0, 3)
    assert d.owner is Owner.ENCOURAGE


def test_encourage_stays_on_correct():
    d = run(State.ENCOURAGE, 0, 3, Intent.ANSWER, Verdict.CORRECT)
    assert d.state is State.ENCOURAGE
    assert d.correct_streak == 4


# ---------- 规则 #9：鼓励态答错回到引导 ----------
def test_a8_encourage_wrong_returns_to_guide():
    d = run(State.ENCOURAGE, 0, 5, Intent.ANSWER, Verdict.INCORRECT)
    assert (d.state, d.wrong_streak, d.correct_streak) == (State.GUIDE, 1, 0)
    assert d.owner is Owner.GUIDE


# ---------- 规则 #11：uncertain 不计数 ----------
@pytest.mark.parametrize("state,wrong,correct", [
    (State.GUIDE, 1, 0), (State.STRATEGY, 3, 0), (State.ENCOURAGE, 0, 4),
])
def test_a9_uncertain_does_nothing(state: State, wrong: int, correct: int):
    d = run(state, wrong, correct, Intent.ANSWER, Verdict.UNCERTAIN)
    assert (d.state, d.wrong_streak, d.correct_streak) == (state, wrong, correct)


def test_answer_without_verdict_treated_as_uncertain():
    d = run(State.GUIDE, 1, 0, Intent.ANSWER, None)
    assert (d.state, d.wrong_streak) == (State.GUIDE, 1)


# ---------- 规则 #12：固定话术 ----------
def test_a10_plea_for_answer_is_fixed_without_counting():
    d = run(State.STRATEGY, 3, 0, Intent.PLEA_FOR_ANSWER)
    assert d.owner is Owner.FIXED
    assert d.is_fixed is True
    assert (d.state, d.wrong_streak) == (State.STRATEGY, 3)


def test_a11_offtopic_is_fixed_without_counting():
    d = run(State.ENCOURAGE, 0, 3, Intent.OFFTOPIC)
    assert d.owner is Owner.FIXED
    assert (d.state, d.correct_streak) == (State.ENCOURAGE, 3)


# ---------- 规则 #10：新任务 / 新会话归零 ----------
@pytest.mark.parametrize("state,wrong,correct", [
    (State.STRATEGY, 6, 0), (State.ENCOURAGE, 0, 5),
])
def test_a14_new_task_resets_everything(state: State, wrong: int, correct: int):
    d = run(state, wrong, correct, Intent.NEW_TASK)
    assert (d.state, d.wrong_streak, d.correct_streak) == (State.GUIDE, 0, 0)
    assert d.owner is Owner.GUIDE


# ---------- question 不计数 ----------
@pytest.mark.parametrize("state,owner", [
    (State.GUIDE, Owner.GUIDE),
    (State.STRATEGY, Owner.STRATEGY),
    (State.ENCOURAGE, Owner.ENCOURAGE),
])
def test_question_keeps_state_and_counters(state: State, owner: Owner):
    d = run(state, 1, 2, Intent.QUESTION)
    assert (d.state, d.wrong_streak, d.correct_streak) == (state, 1, 2)
    assert d.owner is owner


# ---------- 自定义阈值 ----------
def test_custom_thresholds():
    d = transition(
        DecisionInput(State.GUIDE, 0, 0, Intent.ANSWER, Verdict.INCORRECT),
        wrong_threshold=1, correct_threshold=2,
    )
    assert d.state is State.STRATEGY

    d = transition(
        DecisionInput(State.GUIDE, 0, 1, Intent.ANSWER, Verdict.CORRECT),
        wrong_threshold=1, correct_threshold=2,
    )
    assert d.state is State.ENCOURAGE


# ---------- 全转移闭环：任意状态 + 任意事件都不会崩 ----------
def test_all_combinations_are_total():
    for state in State:
        for intent in Intent:
            for verdict in (Verdict.CORRECT, Verdict.INCORRECT, Verdict.UNCERTAIN, None):
                d = run(state, 0, 0, intent, verdict)
                assert isinstance(d.state, State)
                assert d.wrong_streak >= 0 and d.correct_streak >= 0
