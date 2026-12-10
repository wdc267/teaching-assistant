"""对话编排：判定 → 状态转移 → 生成 → 落库（PRD 第 6/7/9 节）。

这里只有"编排"，没有任何业务判断逻辑：
- 对错与意图：judge.py
- 状态怎么变：state_machine.py（纯函数）
- 怎么说话：prompts/*.md
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from weakref import WeakKeyDictionary

from app.config import Settings
from app.db import repo
from app.db.models import ChatSession
from app.domain import constants as C
from app.domain.enums import Intent, Owner, State, Verdict
from app.domain.state_machine import Decision, DecisionInput, transition
from app.llm.base import ChatLLM, LLMError
from app.services import guard, input_filter, knowledge, memory, ratelimit, syntax_check
from app.services.agents import GenRequest, stream_reply
from app.services.context import build_context, first_user_message, make_title
from app.services.judge import JudgeResult, judge
from app.services.summary import maybe_summarize, summary_coverage

logger = logging.getLogger(__name__)

# 系统兜底话术不是教学引导，不能写进任务卡的「已给引导」
_SCRIPTED_TEXTS = {
    C.TEXT_GUARD_FALLBACK,
    C.TEXT_LLM_ERROR,
    C.TEXT_PLEA_FOR_ANSWER,
    C.TEXT_OFFTOPIC,
    C.TEXT_JUDGE_UNAVAILABLE,
}

GUARD_RETRY_NOTE = (
    "\n\n【系统约束】你上一次的回复包含代码或答案内容，已被拦截。"
    "请重新回答，本次绝对禁止出现任何代码、函数名、变量名或数值答案。"
    "特别注意：不要复述学生消息里的代码片段（例如 s=0、range(1,101)），"
    "用自然语言描述即可（如\"你想先给那个量一个起点值\"）。"
)


@dataclass(slots=True)
class TurnResult:
    """一轮对话的结果，供 API 层与测试使用。"""

    decision: Decision
    judge: JudgeResult
    text: str
    guard_hit: bool = False
    latency_ms: int = 0


def _history_dicts(messages: list[Any]) -> list[dict[str, str]]:
    return [{"role": m.role, "content": m.content} for m in messages]


# 同会话串行化：一轮对话是"读快照 → 算下一状态 → 整体写回"，
# 并发两轮会互相覆盖计数器（B1.3）。按 session_id 加进程内锁即可，
# 与"单 worker"部署约束一致（PRD 13.3）。
# 按事件循环分桶：asyncio.Lock 绑定首次使用它的 loop，测试里每个请求
# 可能在不同 loop 上执行，共用一把锁会抛 RuntimeError。
_locks: WeakKeyDictionary[Any, dict[int, asyncio.Lock]] = WeakKeyDictionary()


def session_lock(session_id: int) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    per_loop = _locks.setdefault(loop, {})
    lock = per_loop.get(session_id)
    if lock is None:
        lock = asyncio.Lock()
        per_loop[session_id] = lock
    return lock


async def _persist_user(session_id: int, text: str, jr: JudgeResult, before: State) -> None:
    await repo.add_message(
        session_id,
        role="user",
        content=text,
        intent=jr.intent.value,
        verdict=jr.verdict.value if jr.verdict else None,
        confidence=jr.confidence,
        core_confusion=jr.core_confusion or None,
        state_before=before.value,
    )


async def _persist_assistant(
    session_id: int,
    *,
    text: str,
    d: Decision,
    guard_hit: bool,
    latency_ms: int,
    task: str | None = None,
    core_confusion: str | None = None,
    task_card: str | None = None,
    usage_json: str | None = None,
) -> None:
    await repo.add_message(
        session_id,
        role="assistant",
        content=text,
        agent=d.owner.value,
        state_after=d.state.value,
        guard_hit=guard_hit,
        latency_ms=latency_ms,
        usage_json=usage_json,
    )
    # 会话状态与判定附加信息一次写完，避免同一轮两次 UPDATE
    await repo.update_session_state(
        session_id,
        state=d.state.value,
        wrong_streak=d.wrong_streak,
        correct_streak=d.correct_streak,
        task=task,
        core_confusion=core_confusion,
        task_card=task_card,
    )


# 开头发言先攒一小段再输出。LLM 常在开头复述学生的代码（"你把 s=0 改成…"），
# 攒一点再检查，可以把这类早期泄漏挡在真正发给学生之前。
#
# 但只按字数攒会让短回复吃亏：引导语本身就 20–40 字，攒够 40 字等同于
# "整段生成完才显示"，首字延迟被拉满。因此改为字数或时间双阈值，先到先发：
# 即使模型吐字很慢，250ms 后也一定把已有内容发出去。
GUARD_PRELUDE_CHARS = 40
GUARD_PRELUDE_MS = 250


async def _generate(
    llm: ChatLLM,
    settings: Settings,
    req: GenRequest,
    *,
    usage_out: list[dict] | None = None,
) -> AsyncIterator[tuple[str, str]]:
    """产出 ("delta", text) / ("reset", reason)，带边流边校验。"""
    buffer = ""
    emitted = False
    first_chunk_at: float | None = None

    async for chunk in stream_reply(llm, settings, req, usage_out=usage_out):
        if first_chunk_at is None:
            first_chunk_at = time.perf_counter()
        buffer += chunk
        hit, rule = guard.check(buffer)
        if hit:
            logger.info("guard hit: %s", rule)
            yield ("reset", rule)
            return

        if not emitted:
            waited_ms = (time.perf_counter() - first_chunk_at) * 1000
            if len(buffer) < GUARD_PRELUDE_CHARS and waited_ms < GUARD_PRELUDE_MS:
                continue  # 还没攒够，也没等够时间
            emitted = True
            yield ("delta", buffer)
            continue

        yield ("delta", chunk)

    # 流结束时若还没发出（回复很短），补发，避免整段丢失
    if not emitted and buffer:
        yield ("delta", buffer)


async def run_turn(
    llm: ChatLLM,
    settings: Settings,
    session: ChatSession,
    message: str,
) -> tuple[JudgeResult, Decision, GenRequest | None, dict, dict | None]:
    """第一步：判定 + 转移。返回后续生成所需的信息。

    注意：这里**不落库**。学生消息由 chat_stream 在确认能生成回复后再写，
    避免"判定成功、生成失败"时历史里留下一条没有回复的用户消息，
    导致学生重试后出现重复消息。

    返回值依次为：判定、状态决策、生成请求（固定话术时为 None）、
    合并后的任务卡、长期画像（仅会话首个教学轮计算，否则为 None）。
    """
    messages = await repo.list_messages(session.id)  # type: ignore[arg-type]
    history = _history_dicts(messages)
    first_turn = not messages
    # 「首个教学轮」而非严格首条消息：若首条是固定话术（索要答案/离题），
    # 画像仍应在第一次真正生成时注入，否则这个会话永远拿不到长期背景。
    first_teaching_turn = not any(
        m.role == "assistant" and m.agent in {"guide", "strategy", "encourage"}
        for m in messages
    )
    # 窗口起点 = 摘要覆盖条数（PRD 8.3.3 边界同源）；判定的生成共用同一份窗口
    ctx = build_context(
        history, settings, covered=summary_coverage(session.summary)
    )
    first_question = first_user_message(history)

    # 静态语法检查（附录 B3 降级实现）：只解析、不执行，
    # 结果只注入判定；绝不能传给 GenRequest。
    syntax_evidence = syntax_check.render_checks(
        syntax_check.check_message(message)
    )
    jr = await judge(
        llm,
        settings,
        task=session.task or "",
        state=session.state,
        core_confusion=session.core_confusion or "",
        first_question=first_question,
        history=ctx.window,
        message=message,
        syntax_evidence=syntax_evidence,
    )

    # 判定器给出的题目优先；本轮没识别出题目时沿用会话里已有的
    task = jr.task or session.task or ""

    # 任务卡（附录 B2.4）：不额外调模型，从判定结果确定性合并。
    # 生成侧注入的是「本轮之前」的卡片：本轮的 task/core_confusion 已单独注入，
    # 放进卡片只会重复；本轮信息在生成结束后一并落库，供下一轮使用。
    previous_card = memory.load_card(session.task_card)
    # 只有「明确换了新题且识别出了新题目」才重置；一句含糊的"下一题"不清空旧卡
    reset_card = first_turn or (
        jr.intent is Intent.NEW_TASK
        and bool(jr.task)
        and jr.task != (session.task or "")
    )
    card = memory.merge_judge(
        previous_card,
        task=task,
        confirmed=jr.confirmed if jr.verdict is Verdict.CORRECT else "",
        blocker=(
            jr.core_confusion
            if jr.verdict is Verdict.INCORRECT or jr.intent is Intent.QUESTION
            else ""
        ),
        student_question=message if jr.intent is Intent.QUESTION else "",
        solved=jr.verdict is Verdict.CORRECT,
        reset=reset_card,
    )
    visible_card = memory.empty_card() if reset_card else previous_card

    before = State(session.state)
    decision = transition(
        DecisionInput(
            state=before,
            wrong_streak=session.wrong_streak,
            correct_streak=session.correct_streak,
            intent=jr.intent,
            verdict=jr.verdict,
        ),
        wrong_threshold=settings.wrong_threshold,
        correct_threshold=settings.correct_threshold,
    )

    # 长期画像（附录 B2.5/B2.6）：只在该会话第一个真正生成的教学轮计算并注入。
    # 固定话术轮不计算，留给下一次真正生成；判定不可用轮同样不计算。
    profile = None
    if first_teaching_turn and jr.raw_ok and not decision.is_fixed:
        profile = memory.build_profile(
            await repo.profile_rows(
                session.student_id,  # type: ignore[arg-type]
                exclude_session_id=session.id,
                limit_sessions=memory.PROFILE_SESSION_WINDOW,
            )
        )

    # 教材 RAG（附录 B4.6）：只进生成侧，且只在 GUIDE/STRATEGY 的教学轮检索。
    # 固定话术、ENCOURAGE 与判定不可用轮直接跳过；检索失败由 knowledge 降级为空串。
    references = ""
    if (
        settings.rag_enabled
        and jr.raw_ok
        and not decision.is_fixed
        and decision.owner in (Owner.GUIDE, Owner.STRATEGY)
    ):
        references = await knowledge.retrieve(
            knowledge.build_query(
                message,
                task,
                jr.core_confusion or session.core_confusion or "",
            ),
            settings,
        )

    req = None
    if not decision.is_fixed:
        req = GenRequest(
            owner=decision.owner,
            task=task,
            state=decision.state.value,
            core_confusion=jr.core_confusion or session.core_confusion or "",
            first_question=first_question,
            summary=session.summary,
            history=ctx.window,
            message=message,
            task_card=memory.render_card(visible_card),
            profile=memory.render_profile(profile),
            references=references,
        )
    return jr, decision, req, card, profile


def fixed_text(intent: Intent) -> str:
    if intent is Intent.PLEA_FOR_ANSWER:
        return C.TEXT_PLEA_FOR_ANSWER
    if intent is Intent.OFFTOPIC:
        return C.TEXT_OFFTOPIC
    return C.TEXT_LLM_ERROR


async def chat_stream(
    llm: ChatLLM,
    settings: Settings,
    session: ChatSession,
    message: str,
) -> AsyncIterator[dict[str, Any]]:
    """完整的一轮：产出 SSE 事件字典，并在结束时落库。

    同会话全程串行：锁覆盖"读状态 → 判定 → 生成 → 写回"，
    否则并发两轮会各自拿着旧快照算下一状态，后写的覆盖先写的。
    """
    session_id = session.id  # type: ignore[assignment]
    async with session_lock(session_id):
        async for ev in _chat_stream_locked(llm, settings, session, message):
            yield ev


async def _chat_stream_locked(
    llm: ChatLLM,
    settings: Settings,
    session: ChatSession,
    message: str,
) -> AsyncIterator[dict[str, Any]]:
    started = time.perf_counter()
    session_id = session.id  # type: ignore[assignment]

    # 拿到锁后重新读一次会话，否则用的是路由层的旧快照（并发时的核心问题）
    fresh = await repo.get_session(session_id)
    if fresh is not None:
        session = fresh
    before = State(session.state)

    # 输入侧过滤（附录 B6.4）：命中直接返回固定话术，不进模型、不进状态机。
    # 与 offtopic 同类落库，保证教师端能看到这条被拦下的消息。
    blocked = input_filter.check(message, settings)
    if blocked is not None:
        yield {"event": "delta", "data": {"text": blocked}}
        jr_blocked = JudgeResult(
            intent=Intent.OFFTOPIC,
            verdict=None,
            task=session.task or "",
            core_confusion="",
            confidence=0.0,
        )
        decision_blocked = transition(
            DecisionInput(
                state=before,
                wrong_streak=session.wrong_streak,
                correct_streak=session.correct_streak,
                intent=Intent.OFFTOPIC,
                verdict=None,
            ),
            wrong_threshold=settings.wrong_threshold,
            correct_threshold=settings.correct_threshold,
        )
        await _persist_user(session_id, message, jr_blocked, before)
        await _persist_assistant(
            session_id, text=blocked, d=decision_blocked,
            guard_hit=False, latency_ms=int((time.perf_counter() - started) * 1000),
        )
        yield {"event": "done", "data": {}}
        return

    # 速率限制（附录 B6.3）：超限不调模型、不落库，学生稍后重发即可
    reason = ratelimit.check(session.student_id, settings)
    if reason is not None:
        logger.info("rate limited: session_id=%s reason=%s", session_id, reason)
        yield {"event": "delta", "data": {"text": C.TEXT_RATE_LIMITED}}
        yield {"event": "error", "data": {"code": "rate_limited", "retryable": True}}
        return

    # 全局并发槽位：等不到就快速失败，不让请求无限排队
    try:
        async with ratelimit.llm_slot(settings):
            async for ev in _run_locked_turn(
                llm, settings, session, message, before, started
            ):
                yield ev
    except ratelimit.SlotBusy:
        logger.info("llm slot busy: session_id=%s", session_id)
        yield {"event": "delta", "data": {"text": C.TEXT_BUSY}}
        yield {"event": "error", "data": {"code": "busy", "retryable": True}}


def _sum_usage(parts: list[dict]) -> str | None:
    """把多次生成调用的 usage 合并成一条 JSON（附录 B5.3，只记录不核算）。

    护栏重写会让同一轮产生两次调用，calls 与 token 都累加；字段缺失记为 0，
    不因为上游没返回 usage 就让整轮落库失败。
    """
    if not parts:
        return None
    prompt = sum(int(p.get("prompt_tokens") or 0) for p in parts)
    completion = sum(int(p.get("completion_tokens") or 0) for p in parts)
    return json.dumps(
        {
            "model": parts[-1].get("model") or "",
            "calls": len(parts),
            "prompt_tokens": prompt,
            "completion_tokens": completion,
        },
        ensure_ascii=False,
    )


async def _run_locked_turn(
    llm: ChatLLM,
    settings: Settings,
    session: ChatSession,
    message: str,
    before: State,
    started: float,
) -> AsyncIterator[dict[str, Any]]:
    """已拿到会话锁与全局槽位后的一轮：判定 → 生成 → 落库。"""
    session_id = session.id  # type: ignore[assignment]

    try:
        async with asyncio.timeout(settings.turn_timeout):
            async for ev in _turn_events(
                llm, settings, session, message, before, started
            ):
                yield ev
    except TimeoutError:
        # 硬超时（附录 B6.6）：按生成失败处理，学生可重试
        logger.warning("turn timeout: session_id=%s", session_id)
        yield {"event": "error", "data": {"code": "llm_error", "retryable": True}}


async def _turn_events(
    llm: ChatLLM,
    settings: Settings,
    session: ChatSession,
    message: str,
    before: State,
    started: float,
) -> AsyncIterator[dict[str, Any]]:
    session_id = session.id  # type: ignore[assignment]
    jr, decision, req, card, profile = await run_turn(llm, settings, session, message)

    # 判定服务不可用：不能静默按 uncertain 继续，否则学生会以为系统正常
    if not jr.raw_ok:
        text = C.TEXT_JUDGE_UNAVAILABLE
        yield {"event": "delta", "data": {"text": text}}
        yield {"event": "error", "data": {"code": "judge_unavailable", "retryable": True}}
        # 不落库、不改状态：这一轮视为未发生
        return

    # 固定话术：不调 LLM
    if decision.is_fixed or req is None:
        text = fixed_text(jr.intent)
        yield {"event": "delta", "data": {"text": text}}
        await _persist_user(session_id, message, jr, before)
        await _persist_assistant(
            session_id, text=text, d=decision,
            guard_hit=False, latency_ms=int((time.perf_counter() - started) * 1000),
            task=jr.task or None, core_confusion=jr.core_confusion or None,
            task_card=memory.dump_card(card),
        )
        yield {"event": "done", "data": {}}
        return

    collected: list[str] = []
    guard_hit = False
    usage_parts: list[dict] = []

    try:
        async for kind, payload in _generate(llm, settings, req, usage_out=usage_parts):
            if kind == "delta":
                collected.append(payload)
                yield {"event": "delta", "data": {"text": payload}}
            elif kind == "reset":
                guard_hit = True
                yield {"event": "reset", "data": {"reason": "guard"}}
                collected.clear()
                break
    except LLMError as exc:
        logger.warning("generate failed: %s", exc)
        if not collected:
            yield {"event": "error", "data": {"code": "llm_error", "retryable": True}}
            # 不落库：学生可重试
            return
        # 已经流出一部分：按已有内容收尾，不让学生看到半句 + 报错

    # 命中护栏：重写一次（非流式拼接），仍失败给兜底话术
    if guard_hit:
        text = ""
        try:
            retry_req = GenRequest(
                owner=req.owner,
                task=req.task,
                state=req.state,
                core_confusion=req.core_confusion,
                first_question=req.first_question,
                summary=req.summary,
                history=req.history,
                message=req.message + GUARD_RETRY_NOTE,
                task_card=req.task_card,
                profile=req.profile,
                references=req.references,
            )
            async for kind, payload in _generate(
                llm, settings, retry_req, usage_out=usage_parts
            ):
                if kind == "delta":
                    text += payload
                    yield {"event": "delta", "data": {"text": payload}}
                elif kind == "reset":
                    text = ""
                    break
        except LLMError:
            text = ""
        if not text:
            text = C.TEXT_GUARD_FALLBACK
            yield {"event": "delta", "data": {"text": text}}
        collected = [text]

    final_text = "".join(collected).strip() or C.TEXT_LLM_ERROR
    latency = int((time.perf_counter() - started) * 1000)

    # 从本轮回复补充「已给引导」与「当前疑问」（附录 B2.4）。
    # 兜底话术不是教学引导，不能变成下一轮的"已给引导"。
    if final_text not in _SCRIPTED_TEXTS:
        card = memory.merge_reply(card, agent=decision.owner.value, text=final_text)

    # 一次写入（不逐 token 写库，PRD 13.3 写竞争）；先写学生消息保证 id 顺序
    await _persist_user(session_id, message, jr, before)
    await _persist_assistant(
        session_id, text=final_text, d=decision,
        guard_hit=guard_hit, latency_ms=latency,
        task=jr.task or None, core_confusion=jr.core_confusion or None,
        task_card=memory.dump_card(card), usage_json=_sum_usage(usage_parts),
    )
    if profile is not None:
        await repo.upsert_profile(session.student_id, profile)

    # 首条消息生成标题
    if session.title == C.DEFAULT_SESSION_TITLE:
        await repo.rename_session(session_id, make_title(message))

    # 异步摘要，不阻塞响应。
    # 必须持有强引用：create_task 的返回值若被 GC 回收，任务会被中途取消，
    # 并在连接池状态里留下 CancelledError。
    #
    # 注意：本任务**不持有** session_lock——摘要失败只是降级，不能因为它
    # 卡住而阻塞学生下一轮消息。
    task = asyncio.create_task(_maybe_resummarize(llm, settings, session_id))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)

    yield {"event": "done", "data": {"latency_ms": latency}}


_background_tasks: set[asyncio.Task] = set()


async def _maybe_resummarize(
    llm: ChatLLM, settings: Settings, session_id: int
) -> None:
    try:
        s = await repo.get_session(session_id)
        if s is None:
            return
        msgs = await repo.list_messages(session_id)
        history = _history_dicts(msgs)
        new_summary = await maybe_summarize(
            llm, settings, history=history, existing_summary=s.summary
        )
        if new_summary != s.summary:
            from app.db import session as db_session

            async with db_session.SessionFactory() as db:
                row = await db.get(type(s), session_id)
                if row is not None:
                    row.summary = new_summary
                    await db.commit()
    except asyncio.CancelledError:
        # 服务关闭或任务被取消：无需告警，也绝不向外抛
        return
    except Exception:  # noqa: BLE001 - 摘要失败绝不影响主流程
        logger.exception("background summary failed")
