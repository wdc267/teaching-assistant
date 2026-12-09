"""状态机 —— 纯函数，不依赖 LLM、数据库、网络（PRD 第 7 节）。

设计铁律：状态转移由代码执行，不由 LLM 决定。
LLM 只提供 (intent, verdict)，其余全部在这里计算，因此可 100% 单测覆盖。

本系统不设独立反思环节：连续答对达到阈值即进入鼓励态。

用法::

    d = transition(
        DecisionInput(state=State.GUIDE, wrong_streak=1, correct_streak=0,
                      intent=Intent.ANSWER, verdict=Verdict.INCORRECT),
        wrong_threshold=2, correct_threshold=3,
    )
    d.state  # -> State.STRATEGY
"""

from __future__ import annotations

from dataclasses import dataclass

from app.domain.enums import Intent, Owner, State, Verdict

# 当前状态默认由谁生成回复（对应 PRD 7.2「回复生成者」列）
_DEFAULT_OWNER: dict[State, Owner] = {
    State.GUIDE: Owner.GUIDE,
    State.STRATEGY: Owner.STRATEGY,
    State.ENCOURAGE: Owner.ENCOURAGE,
}


@dataclass(frozen=True, slots=True)
class DecisionInput:
    state: State
    wrong_streak: int
    correct_streak: int
    intent: Intent
    verdict: Verdict | None = None


@dataclass(frozen=True, slots=True)
class Decision:
    state: State
    wrong_streak: int
    correct_streak: int
    owner: Owner

    is_fixed: bool = False
    """frozen=True: 固定话术，不调用 LLM"""

    state_changed: bool = False
    """与进入前是否发生了状态变化，用于日志与前端（不展示）"""


def transition(
    data: DecisionInput,
    *,
    wrong_threshold: int = 2,
    correct_threshold: int = 3,
) -> Decision:
    state, wrong, correct = data.state, data.wrong_streak, data.correct_streak

    def build(
        *,
        state: State | None = None,
        wrong: int | None = None,
        correct: int | None = None,
        owner: Owner | None = None,
        is_fixed: bool = False,
    ) -> Decision:
        new_state = state if state is not None else data.state
        return Decision(
            state=new_state,
            wrong_streak=data.wrong_streak if wrong is None else wrong,
            correct_streak=data.correct_streak if correct is None else correct,
            owner=owner or _DEFAULT_OWNER[new_state],
            is_fixed=is_fixed,
            state_changed=new_state != data.state,
        )

    # --- 不进入计数的消息（PRD 7.2 #10 / #11 / #12）---
    if data.intent is Intent.NEW_TASK:
        return build(state=State.GUIDE, wrong=0, correct=0)

    if data.intent is Intent.PLEA_FOR_ANSWER:
        return build(owner=Owner.FIXED, is_fixed=True)

    if data.intent is Intent.OFFTOPIC:
        return build(owner=Owner.FIXED, is_fixed=True)

    if data.intent is Intent.QUESTION:
        return build()  # 不计数，当前状态的智能体继续

    # --- 以下均为作答（intent == ANSWER）---
    verdict = data.verdict or Verdict.UNCERTAIN

    if verdict is Verdict.UNCERTAIN:
        # 宁可漏判，不可误伤（PRD 6.3）
        return build()

    if verdict is Verdict.CORRECT:
        new_wrong = 0  # 任何一次答对都清零试错
        new_correct = correct + 1
        if new_correct >= correct_threshold:
            # 规则 #4 / #7 / #8：进入或保持在鼓励态
            return build(state=State.ENCOURAGE, wrong=new_wrong, correct=new_correct)
        # 规则 #3 / #6：降级回引导（含"策略辅助后答对"）
        return build(state=State.GUIDE, wrong=new_wrong, correct=new_correct)

    # verdict == INCORRECT
    new_wrong = wrong + 1
    new_correct = 0

    if state is State.STRATEGY:
        # 规则 #5：策略态持续答错，继续保持，不升级也不退出
        return build(state=State.STRATEGY, wrong=new_wrong, correct=new_correct)

    if new_wrong >= wrong_threshold:
        # 规则 #2：升级到策略
        return build(state=State.STRATEGY, wrong=new_wrong, correct=new_correct)

    # 规则 #1 / #9：引导态首次答错
    return build(state=State.GUIDE, wrong=new_wrong, correct=new_correct)
