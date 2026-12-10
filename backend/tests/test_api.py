from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from fastapi.testclient import TestClient


@dataclass
class FakeLLM:
    """按队列返回预设判定，生成固定文本。"""

    script: list[dict] = field(default_factory=list)
    replies: list[str] = field(default_factory=list)
    summaries: list[str] = field(default_factory=list)
    judge_calls: int = 0
    reply_calls: int = 0
    text_calls: int = 0
    seen_messages: list[list[dict]] = field(default_factory=list)
    judge_messages: list[list[dict]] = field(default_factory=list)

    async def chat_json(self, messages, *, model, temperature=0.0, timeout=8.0,
                        max_tokens: int | None = None) -> dict:
        self.judge_calls += 1
        self.judge_messages.append(messages)
        if self.script:
            return self.script.pop(0)
        return {"intent": "question", "verdict": None, "task": "",
                "core_confusion": "", "confidence": 0.9}

    async def chat_text(self, messages, *, model, temperature=0.0, timeout=15.0,
                        max_tokens: int | None = None) -> str:
        self.text_calls += 1
        return self.summaries.pop(0) if self.summaries else "学生正在练习循环累加。"

    async def chat_stream(self, messages, *, model, temperature=0.7, timeout=60.0,
                          max_tokens: int | None = None,
                          usage_out: list[dict] | None = None) -> AsyncIterator[str]:
        self.reply_calls += 1
        self.seen_messages.append(messages)
        text = self.replies.pop(0) if self.replies else "你觉得这一步应该怎么做？"
        if usage_out is not None:
            usage_out.append(
                {"model": model, "prompt_tokens": 100, "completion_tokens": 20}
            )
        for i in range(0, len(text), 4):
            yield text[i : i + 4]


def make_client(fake: FakeLLM) -> TestClient:
    from app.api import deps
    from app.main import app

    deps.set_llm(fake)
    return TestClient(app)


def answer(verdict: str, **extra) -> dict:
    return {"intent": "answer", "verdict": verdict, "task": "求 1 到 100 的和",
            "core_confusion": "循环条件写错", "confidence": 0.9, **extra}


def test_need_name_before_anything(db):
    fake = FakeLLM()
    client = make_client(fake)
    r = client.get("/api/me")
    assert r.status_code == 401
    r = client.get("/api/sessions")
    assert r.status_code == 401


def test_lookup_creates_student_and_cookie(db):
    fake = FakeLLM()
    client = make_client(fake)
    r = client.post("/api/students/lookup", json={"name": "姓名张三"})
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "张三"
    assert body["active_session_id"]

    # 再次 lookup 复用同一学生
    r2 = client.post("/api/students/lookup", json={"name": "张三"})
    assert r2.json()["student_id"] == body["student_id"]


def test_full_escalation_flow(db):
    fake = FakeLLM(
        script=[
            answer("incorrect"),   # 第 1 次错 → guide
            answer("incorrect"),   # 第 2 次错 → strategy
            answer("incorrect"),   # 持续错 → 仍 strategy
            answer("correct"),     # 答对 → guide
            answer("correct"),     # 1
            answer("correct"),     # 2
            answer("correct"),     # 3 → encourage
            answer("incorrect"),   # 答错 → guide
        ],
        replies=["再想想第一步？", "先看输入部分。", "还是卡在输入吗？",
                 "这次对了，下一步？", "继续。", "保持。",
                 "连续三次正确，很棒，继续下一题。", "换个角度想想？"],
    )
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "李四"}).json()["active_session_id"]

    def send(text: str) -> str:
        with client.stream("POST", f"/api/sessions/{sid}/messages", json={"content": text}) as r:
            assert r.status_code == 200, r.read()
            out = []
            for line in r.iter_lines():
                if line.startswith("data:"):
                    out.append(json.loads(line[5:].strip()))
        return "".join(d.get("text", "") for d in out)

    assert send("答案应该是5") == "再想想第一步？"

    from app.db import repo
    import asyncio

    async def snap():
        s = await repo.get_session(sid)
        return (s.state, s.wrong_streak, s.correct_streak)

    assert asyncio.run(snap()) == ("guide", 1, 0)
    send("还是不对吧")
    assert asyncio.run(snap()) == ("strategy", 2, 0)
    send("再改一下")
    assert asyncio.run(snap()) == ("strategy", 3, 0)
    send("哦我懂了")
    assert asyncio.run(snap()) == ("guide", 0, 1)
    send("a")
    assert asyncio.run(snap()) == ("guide", 0, 2)
    send("b")
    assert asyncio.run(snap()) == ("encourage", 0, 3)
    send("c")
    assert asyncio.run(snap()) == ("encourage", 0, 4)
    send("还是错了")
    assert asyncio.run(snap()) == ("guide", 1, 0)


def test_plea_for_answer_uses_fixed_text_and_skips_llm(db):
    fake = FakeLLM(script=[{"intent": "plea_for_answer", "verdict": None}])
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "王五"}).json()["active_session_id"]

    with client.stream("POST", f"/api/sessions/{sid}/messages",
                       json={"content": "给我完整代码"}) as r:
        text = "".join(
            json.loads(line[5:].strip()).get("text", "")
            for line in r.iter_lines() if line.startswith("data:")
        )
    assert "无法直接提供完整答案" in text
    assert fake.reply_calls == 0


def test_offtopic_fixed(db):
    fake = FakeLLM(script=[{"intent": "offtopic", "verdict": None}])
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "赵六"}).json()["active_session_id"]
    with client.stream("POST", f"/api/sessions/{sid}/messages",
                       json={"content": "今天吃什么"}) as r:
        text = "".join(
            json.loads(line[5:].strip()).get("text", "")
            for line in r.iter_lines() if line.startswith("data:")
        )
    assert "信息技术课的学习助手" in text


def test_sessions_are_isolated_per_student(db):
    fake1 = FakeLLM()
    client1 = make_client(fake1)
    sid1 = client1.post("/api/students/lookup", json={"name": "甲"}).json()["active_session_id"]

    fake2 = FakeLLM()
    client2 = make_client(fake2)
    sid2 = client2.post("/api/students/lookup", json={"name": "乙"}).json()["active_session_id"]

    assert sid1 != sid2
    # 乙不能访问甲的会话
    assert client2.get(f"/api/sessions/{sid1}").status_code == 404


def test_session_soft_delete_hides_but_keeps_rows(db):
    """学生删除会话：列表与详情都不再可见，但数据库里行还在（只有教师能真删）。"""
    import asyncio

    from app.db import repo

    fake = FakeLLM(script=[answer("incorrect"), answer("incorrect")],
                   replies=["第一步？", "看输入。"], summaries=[])
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "软删"}).json()["active_session_id"]

    for text in ("错1", "错2"):
        with client.stream("POST", f"/api/sessions/{sid}/messages", json={"content": text}) as r:
            r.read()

    assert len(client.get("/api/sessions").json()["items"]) == 1
    assert client.delete(f"/api/sessions/{sid}").status_code == 204

    # 学生视角：列表空、详情 404
    assert client.get("/api/sessions").json()["items"] == []
    assert client.get(f"/api/sessions/{sid}").status_code == 404
    assert client.post(f"/api/sessions/{sid}/messages",
                       json={"content": "还在吗"}).status_code == 404

    # 数据库视角：行与消息都还在，只是 deleted_at 被置位
    async def look():
        s = await repo.get_session(sid)
        return s.deleted_at, len(await repo.list_messages(sid))

    deleted_at, msg_count = asyncio.run(look())
    assert deleted_at is not None
    assert msg_count == 4

    # 重复删除：已经不可见 → 404，不报 500
    assert client.delete(f"/api/sessions/{sid}").status_code == 404


def test_cannot_delete_other_students_session(db):
    fake = FakeLLM()
    client1 = make_client(fake)
    sid1 = client1.post("/api/students/lookup", json={"name": "会话主人"}).json()["active_session_id"]

    client2 = make_client(FakeLLM())
    client2.post("/api/students/lookup", json={"name": "路人"})
    assert client2.delete(f"/api/sessions/{sid1}").status_code == 404

    # 主人仍能访问
    assert client1.get(f"/api/sessions/{sid1}").status_code == 200


def test_overview_reports_only_positive_metrics(db):
    """个人中心只给正向结果，不暴露 wrong_streak / correct_streak / state。"""
    import asyncio

    from app.db import repo

    fake = FakeLLM(
        script=[answer("incorrect"), answer("correct")],
        replies=["再想想。", "很好，继续。"],
        summaries=[],
    )
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "概览"}).json()["active_session_id"]

    for text in ("错1", "对了"):
        with client.stream("POST", f"/api/sessions/{sid}/messages", json={"content": text}) as r:
            r.read()

    body = client.get("/api/me/overview").json()
    assert body["session_count"] == 1
    assert body["turn_count"] == 2
    assert body["task_count"] == 1
    assert body["active_days"] == 1
    assert [t["task"] for t in body["recent_tasks"]] == ["求 1 到 100 的和"]
    assert set(body) == {"session_count", "turn_count", "task_count", "active_days", "recent_tasks"}

    # 删除会话后不再计入统计
    assert client.delete(f"/api/sessions/{sid}").status_code == 204
    after = client.get("/api/me/overview").json()
    assert (after["session_count"], after["turn_count"], after["task_count"]) == (0, 0, 0)

    # 数据库里状态机计数仍在（教师可见），只是学生接口不给
    s = asyncio.run(repo.get_session(sid))
    assert (s.state, s.correct_streak) == ("guide", 1)


def test_overview_requires_name(db):
    client = make_client(FakeLLM())
    assert client.get("/api/me/overview").status_code == 401


def test_history_and_new_session(db):
    fake = FakeLLM(script=[answer("incorrect"), answer("incorrect")],
                   replies=["第一步？", "看输入。"])
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "丙"}).json()["active_session_id"]

    for text in ("错1", "错2"):
        with client.stream("POST", f"/api/sessions/{sid}/messages", json={"content": text}) as r:
            r.read()

    detail = client.get(f"/api/sessions/{sid}").json()
    assert len(detail["messages"]) == 4
    assert detail["session"]["title"] == "错1"

    lst = client.get("/api/sessions").json()
    assert len(lst["items"]) == 1

    new_id = client.post("/api/sessions").json()["id"]
    assert new_id != sid
    assert len(client.get("/api/sessions").json()["items"]) == 2

    # 新会话状态归零
    from app.db import repo
    import asyncio

    fresh = asyncio.run(repo.get_session(new_id))
    assert (fresh.state, fresh.wrong_streak) == ("guide", 0)
    assert client.get(f"/api/sessions/{new_id}").json()["messages"] == []


class FailingLLM(FakeLLM):
    async def chat_stream(self, messages, *, model, temperature=0.7, timeout=60.0,
                          max_tokens: int | None = None,
                          usage_out: list[dict] | None = None):
        from app.llm.base import LLMError
        raise LLMError("upstream down")
        yield ""  # pragma: no cover


def test_generate_failure_persists_nothing(db):
    """生成失败时不应落库，学生重试不会产生重复的用户消息。"""
    fake = FailingLLM(script=[answer("incorrect")])
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "丁"}).json()["active_session_id"]

    with client.stream("POST", f"/api/sessions/{sid}/messages",
                       json={"content": "我不太会"}) as r:
        body = r.read().decode()

    assert "llm_error" in body
    detail = client.get(f"/api/sessions/{sid}").json()
    assert detail["messages"] == []

    from app.db import repo
    import asyncio

    s = asyncio.run(repo.get_session(sid))
    # 状态未推进，计数未变
    assert (s.state, s.wrong_streak, s.correct_streak) == ("guide", 0, 0)


def test_internal_stream_error_logs_safe_stack(db, monkeypatch, caplog):
    """内部异常保留定位信息，不把学生正文或异常中的密钥写入日志/SSE。"""
    from app.api import routes

    client = make_client(FakeLLM())
    sid = client.post("/api/students/lookup", json={"name": "内部异常测试"}).json()["active_session_id"]
    student_text = "这是一条不应该写入日志的学生原文"
    secret = "sk-test-private-token"

    async def broken_stream(*_args, **_kwargs):
        # 模拟 SQL/上游异常把输入和敏感请求参数带在异常消息里。
        raise RuntimeError(f"{student_text} {secret}")
        yield {}  # pragma: no cover

    monkeypatch.setattr(routes, "chat_stream", broken_stream)
    with caplog.at_level(logging.ERROR, logger="app.api.routes"):
        with client.stream("POST", f"/api/sessions/{sid}/messages",
                           json={"content": student_text}) as r:
            assert r.status_code == 200
            lines = list(r.iter_lines())

    assert "event: error" in lines
    payloads = [json.loads(line[5:].strip()) for line in lines if line.startswith("data:")]
    assert payloads == [{"code": "internal", "retryable": True}]
    assert "event: done" not in lines

    records = [record for record in caplog.records if record.name == "app.api.routes"]
    assert len(records) == 1
    record = records[0]
    assert record.levelno == logging.ERROR
    message = record.getMessage()
    assert f"session_id={sid}" in message
    assert "exception_type=RuntimeError" in message
    assert "routes.py" in message
    assert "broken_stream" in message
    assert record.exc_info is None  # 避免默认 formatter 把原始异常消息追加到日志
    assert student_text not in caplog.text
    assert secret not in caplog.text
    assert student_text not in "\n".join(lines)
    assert secret not in "\n".join(lines)
    assert client.get(f"/api/sessions/{sid}").json()["messages"] == []


class LeakyLLM(FakeLLM):
    """第一次输出泄漏代码，第二次正常。"""

    def __init__(self, script: list[dict] | None = None) -> None:
        super().__init__(script=script or [])
        self.calls = 0

    async def chat_stream(self, messages, *, model, temperature=0.7, timeout=60.0,
                          max_tokens: int | None = None,
                          usage_out: list[dict] | None = None):
        import asyncio
        self.calls += 1
        if usage_out is not None:
            usage_out.append(
                {"model": model, "prompt_tokens": 100, "completion_tokens": 20}
            )
        text = "你可以写 print(x) 试试" if self.calls == 1 else "你觉得这一步应该先做什么？"
        for ch in text:
            await asyncio.sleep(0)
            yield ch


def test_guard_resets_and_rewrites(db):
    fake = LeakyLLM(script=[answer("incorrect")])
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "戊"}).json()["active_session_id"]

    with client.stream("POST", f"/api/sessions/{sid}/messages",
                       json={"content": "不会写"}) as r:
        lines = [l for l in r.iter_lines() if l.startswith("event:")]

    assert any("reset" in l for l in lines)
    assert fake.calls == 2  # 触发了一次重写

    detail = client.get(f"/api/sessions/{sid}").json()
    assistant = detail["messages"][-1]
    assert assistant["role"] == "assistant"
    assert "print(" not in assistant["content"]


def test_judge_unavailable_is_announced_and_not_counted(db):
    """判定彻底失败时必须明确告知学生，且不推进状态。"""

    class DeadJudgeLLM(FakeLLM):
        async def chat_json(self, messages, *, model, temperature=0.0, timeout=8.0,
                            max_tokens: int | None = None) -> dict:
            from app.llm.base import LLMError
            raise LLMError("judge down")

    client = make_client(DeadJudgeLLM())
    sid = client.post("/api/students/lookup", json={"name": "判定失败"}).json()["active_session_id"]

    with client.stream("POST", f"/api/sessions/{sid}/messages",
                       json={"content": "我不太会"}) as r:
        body = r.read().decode()

    assert "judge_unavailable" in body
    assert "这一轮不计入" in body

    from app.db import repo
    import asyncio

    s = asyncio.run(repo.get_session(sid))
    assert (s.state, s.wrong_streak, s.correct_streak) == ("guide", 0, 0)
    assert client.get(f"/api/sessions/{sid}").json()["messages"] == []


def test_task_contract_reaches_generation(db):
    """B1.2：判定器给出的题目要进入生成上下文首行，不能恒为空。"""
    fake = FakeLLM(
        script=[{"intent": "answer", "verdict": "correct",
                 "task": "求 1 到 100 的和", "core_confusion": "累加变量位置",
                 "confidence": 0.9}],
    )
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "题目"}).json()["active_session_id"]

    with client.stream("POST", f"/api/sessions/{sid}/messages",
                       json={"content": "s应该是5050"}) as r:
        r.read()

    user_content = fake.seen_messages[-1][-1]["content"]
    assert "当前任务：求 1 到 100 的和" in user_content

    from app.db import repo
    import asyncio

    s = asyncio.run(repo.get_session(sid))
    assert s.task == "求 1 到 100 的和"


def test_task_kept_when_turn_does_not_restate_it(db):
    """本轮判定没识别出题目时，沿用会话里已有的题目，不能被清空。"""
    fake = FakeLLM(
        script=[
            {"intent": "answer", "verdict": "incorrect", "task": "循环求阶乘",
             "core_confusion": "", "confidence": 0.9},
            {"intent": "answer", "verdict": "incorrect", "task": "",
             "core_confusion": "", "confidence": 0.9},
        ],
        replies=["先想想初始值。", "再检查循环边界。"],
    )
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "沿用"}).json()["active_session_id"]

    for text in ("我做阶乘", "还是不对"):
        with client.stream("POST", f"/api/sessions/{sid}/messages",
                           json={"content": text}) as r:
            r.read()

    assert "当前任务：循环求阶乘" in fake.seen_messages[-1][-1]["content"]

    from app.db import repo
    import asyncio

    s = asyncio.run(repo.get_session(sid))
    assert s.task == "循环求阶乘"
    assert (s.wrong_streak, s.state) == (2, "strategy")


def test_compaction_keeps_first_question_and_leaves_no_gap(db):
    """A22/A33：长会话压缩后，首问仍在、窗口与摘要首尾相接、摘要不每轮重算。"""
    import asyncio

    from app.config import get_settings
    from app.db import repo
    from app.services import chat_service
    from app.services.context import build_context
    from app.services.summary import summary_coverage

    settings = get_settings()
    settings.context_char_budget = 120
    settings.context_keep_min_messages = 2
    settings.summary_min_new_messages = 2

    fake = FakeLLM(script=[answer("incorrect")] * 10, replies=["再想想。"] * 10)
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "长会话"}).json()["active_session_id"]

    first = "我最初的问题是 for 循环怎么从 1 加到 100？"

    async def drain_background() -> None:
        # 摘要是后台任务：显式等它跑完，测试才可复现
        while chat_service._background_tasks:
            await asyncio.gather(*list(chat_service._background_tasks),
                                 return_exceptions=True)

    async def converse() -> None:
        s = await repo.get_session(sid)
        for i, text in enumerate([first] + [f"第{i}次：还是不对" for i in range(1, 10)]):
            assert s is not None
            async for _ in chat_service.chat_stream(fake, settings, s, text):
                pass
            await drain_background()
            s = await repo.get_session(sid)

    asyncio.run(converse())

    async def snapshot():
        s = await repo.get_session(sid)
        msgs = await repo.list_messages(sid)
        return s, [{"role": m.role, "content": m.content} for m in msgs]

    session, history = asyncio.run(snapshot())
    covered = summary_coverage(session.summary)
    assert session.summary is not None
    assert session.summary.startswith("（已压缩 ")
    assert 0 < covered < len(history)

    # 去抖：9 轮只该摘要一次（不是每轮都调模型）
    assert 1 <= fake.text_calls <= 4

    # 窗口必须从摘要覆盖处开始：摘要 + 窗口正好拼回完整历史（A22）
    ctx = build_context(history, settings, covered=covered)
    assert ctx.start == covered
    assert ctx.window == history[covered:]
    assert [m["content"] for m in history[: ctx.start]] + [
        m["content"] for m in ctx.window
    ] == [m["content"] for m in history]

    # 下一轮生成时：首问原文与摘要同时在场（A33）
    async def last_turn() -> None:
        s = await repo.get_session(sid)
        assert s is not None
        async for _ in chat_service.chat_stream(fake, settings, s, "第10次：还是不对"):
            pass
        await drain_background()

    asyncio.run(last_turn())
    prompt = fake.seen_messages[-1][-1]["content"]
    assert f"本会话最初的问题：{first}" in prompt
    assert f"会话摘要：（已压缩 {covered} 条早期消息）" in prompt
    assert "学生本轮消息：\n<<<STUDENT_MESSAGE\n第10次：还是不对\nSTUDENT_MESSAGE>>>" in prompt


def test_core_confusion_is_recorded_per_message(db):
    """B1.6：卡点逐轮留痕，不只是会话上最新一条。"""
    fake = FakeLLM(
        script=[
            {"intent": "answer", "verdict": "incorrect", "task": "求和",
             "core_confusion": "第一次卡点", "confidence": 0.9},
            {"intent": "answer", "verdict": "incorrect", "task": "求和",
             "core_confusion": "第二次卡点", "confidence": 0.9},
        ],
        replies=["再想想。", "换个方向。"],
    )
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "留痕"}).json()["active_session_id"]

    for text in ("错1", "错2"):
        with client.stream("POST", f"/api/sessions/{sid}/messages",
                           json={"content": text}) as r:
            r.read()

    from app.db import repo
    import asyncio

    async def rows():
        return await repo.list_messages(sid)

    msgs = asyncio.run(rows())
    user_confusions = [m.core_confusion for m in msgs if m.role == "user"]
    assert user_confusions == ["第一次卡点", "第二次卡点"]


def test_concurrent_same_session_does_not_lose_counts(db):
    """B1.3：同会话并发两条错误作答必须累计到 wrong=2 并升级。"""
    import asyncio

    from app.db import repo
    from app.domain.enums import Intent, Verdict
    from app.services import chat_service

    class SlowLLM(FakeLLM):
        async def chat_json(self, messages, *, model, temperature=0.0, timeout=8.0,
                            max_tokens: int | None = None) -> dict:
            await asyncio.sleep(0.02)  # 放大竞态窗口
            return {"intent": "answer", "verdict": "incorrect", "task": "求和",
                    "core_confusion": "卡点", "confidence": 0.9}

        async def chat_stream(self, messages, *, model, temperature=0.7, timeout=60.0,
                              max_tokens: int | None = None,
                              usage_out: list[dict] | None = None):
            self.reply_calls += 1
            await asyncio.sleep(0.02)
            yield "再检查一下。"

    fake = SlowLLM()
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "并发"}).json()["active_session_id"]

    from app.config import get_settings

    settings = get_settings()

    async def one_turn(text: str) -> None:
        s = await repo.get_session(sid)
        async for _ in chat_service.chat_stream(fake, settings, s, text):
            pass

    async def both() -> None:
        await asyncio.gather(one_turn("错A"), one_turn("错B"))

    asyncio.run(both())

    s = asyncio.run(repo.get_session(sid))
    assert (s.wrong_streak, s.state) == (2, "strategy")
    assert fake.reply_calls == 2


def test_short_reply_is_streamed_without_waiting_for_full_generation(db):
    """首字延迟：短回复不应攒够 40 字才发，否则学生要等整段生成完。"""
    import asyncio
    import time

    class SlowChunkLLM(FakeLLM):
        async def chat_stream(self, messages, *, model, temperature=0.7, timeout=60.0,
                              max_tokens: int | None = None,
                              usage_out: list[dict] | None = None):
            self.reply_calls += 1
            for ch in "你先想想需要什么数据？":  # 11 字，远小于 40
                await asyncio.sleep(0.12)
                yield ch

    fake = SlowChunkLLM(script=[answer("incorrect")])
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "首字"}).json()["active_session_id"]

    from app.config import get_settings

    async def first_delta_delay() -> float:
        from app.db import repo
        from app.services import chat_service

        s = await repo.get_session(sid)
        started = time.perf_counter()
        async for ev in chat_service.chat_stream(fake, get_settings(), s, "不会"):
            if ev["event"] == "delta":
                return time.perf_counter() - started
        return 99.0

    delay = asyncio.run(first_delta_delay())
    # 全量生成约 11 * 0.12 = 1.32s；首帧必须在时间阈值附近就出来
    assert delay < 0.8, f"首字延迟 {delay:.2f}s，说明仍在等整段生成"


# ---------- 教师端 ----------
def _teacher_client(fake: FakeLLM, password: str | None = "teacher-pass") -> TestClient:
    """教师端与测试共用 settings 单例；直接改属性即可，无需重启进程。"""
    from app.api import teacher_auth
    from app.config import get_settings

    get_settings().teacher_password = password or ""
    _ = teacher_auth
    client = make_client(fake)
    return client


def _login_teacher(client: TestClient, password: str = "teacher-pass") -> None:
    r = client.post("/api/teacher/login", json={"password": password})
    assert r.status_code == 200, r.text


def _seed_student(client: TestClient, name: str, texts: tuple[str, ...]) -> int:
    sid = client.post("/api/students/lookup", json={"name": name}).json()["active_session_id"]
    for text in texts:
        with client.stream("POST", f"/api/sessions/{sid}/messages", json={"content": text}) as r:
            r.read()
    return sid


def test_teacher_disabled_when_no_password(db):
    """未配置口令时整体关闭，而不是开放一个空口令入口。"""
    client = _teacher_client(FakeLLM(), password=None)
    assert client.get("/api/teacher/students").status_code == 503
    assert client.post("/api/teacher/login", json={"password": ""}).status_code == 422
    assert client.post("/api/teacher/login", json={"password": "x"}).status_code == 503


def test_teacher_requires_login(db):
    client = _teacher_client(FakeLLM())
    assert client.get("/api/teacher/students").status_code == 401
    assert client.get("/api/teacher/me").status_code == 401
    assert client.post("/api/teacher/login", json={"password": "wrong"}).status_code == 401

    _login_teacher(client)
    assert client.get("/api/teacher/me").json()["enabled"] is True


def test_student_cookie_cannot_access_teacher_api(db):
    """两套 cookie 用不同 salt：学生登录态不能越权进教师端。"""
    client = _teacher_client(FakeLLM(), password="teacher-pass")
    client.post("/api/students/lookup", json={"name": "学生甲"})
    assert client.get("/api/teacher/students").status_code == 401


def test_teacher_lists_students_with_internal_metrics(db):
    """教师端要能看到状态机指标——学生端接口刻意不给的东西。"""
    fake = FakeLLM(
        script=[answer("incorrect"), answer("incorrect")],
        replies=["再想想。", "看输入。"],
        summaries=[],
    )
    client = _teacher_client(fake)
    _seed_student(client, "学生乙", ("错1", "错2"))
    _login_teacher(client)

    items = client.get("/api/teacher/students").json()["items"]
    row = next(x for x in items if x["name"] == "学生乙")
    assert row["turn_count"] == 2
    assert row["task_count"] == 1
    assert row["state"] == "strategy"
    assert row["wrong_streak"] == 2


def test_teacher_sees_soft_deleted_sessions_and_can_hard_delete(db):
    import asyncio

    from app.db import repo

    fake = FakeLLM(script=[answer("incorrect")], replies=["再想想。"], summaries=[])
    client = _teacher_client(fake)
    sid = _seed_student(client, "学生丙", ("错1",))
    student_id = client.get("/api/me").json()["student_id"]

    # 学生软删除
    assert client.delete(f"/api/sessions/{sid}").status_code == 204

    _login_teacher(client)
    detail = client.get(f"/api/teacher/students/{student_id}").json()
    assert detail["stats"]["deleted_session_count"] == 1
    assert detail["sessions"][0]["deleted_at"] is not None

    # 教师能看到已删除会话的逐轮留痕
    sd = client.get(f"/api/teacher/sessions/{sid}").json()
    assert len(sd["messages"]) == 2
    assert sd["messages"][0]["intent"] == "answer"
    assert sd["messages"][0]["core_confusion"] == "循环条件写错"
    assert sd["messages"][1]["state_after"] == "guide"

    # 硬删除：库里真的没有了
    assert client.delete(f"/api/teacher/sessions/{sid}").status_code == 204
    assert client.get(f"/api/teacher/sessions/{sid}").status_code == 404

    async def gone():
        return await repo.get_session(sid), await repo.list_messages(sid)

    session_row, msgs = asyncio.run(gone())
    assert session_row is None
    assert msgs == []


def test_teacher_deletes_student_and_all_data(db):
    import asyncio

    from app.db import repo

    fake = FakeLLM(script=[answer("incorrect")], replies=["再想想。"], summaries=[])
    client = _teacher_client(fake)
    sid = _seed_student(client, "学生丁", ("错1",))
    student_id = client.get("/api/me").json()["student_id"]

    _login_teacher(client)
    assert client.delete(f"/api/teacher/students/{student_id}").status_code == 204
    assert client.delete(f"/api/teacher/students/{student_id}").status_code == 404

    async def check():
        return (
            await repo.get_student(student_id),
            await repo.get_session(sid),
            await repo.list_messages(sid),
        )

    student, session_row, msgs = asyncio.run(check())
    assert student is None and session_row is None and msgs == []


def test_teacher_export_csv_with_and_without_anonymize(db):
    fake = FakeLLM(script=[answer("incorrect")], replies=["再想想。"], summaries=[])
    client = _teacher_client(fake)
    _seed_student(client, "学生戊", ("错1",))
    _login_teacher(client)

    plain = client.get("/api/teacher/export.csv")
    assert plain.status_code == 200
    assert plain.headers["content-type"].startswith("text/csv")
    assert "学生戊" in plain.text
    assert "core_confusion" in plain.text.splitlines()[0]

    masked = client.get("/api/teacher/export.csv?anonymize=1")
    assert masked.status_code == 200
    assert "学生戊" not in masked.text
    assert "stu_" in masked.text

    # 未登录不能导出
    anon = _teacher_client(FakeLLM())
    assert anon.get("/api/teacher/export.csv").status_code == 401


def test_chinese_enum_values_are_normalized():
    """模型把枚举翻译成中文时必须能兜住（v4-pro 实测会出现）。"""
    from app.services.judge import parse
    from app.domain.enums import Intent, Verdict

    r = parse({"intent": "回答", "verdict": "正确", "confidence": 0.9})
    assert r.intent is Intent.ANSWER
    assert r.verdict is Verdict.CORRECT

    r = parse({"intent": "提问", "verdict": None})
    assert r.intent is Intent.QUESTION


def test_judge_parses_task_field():
    from app.services.judge import parse

    r = parse({"intent": "answer", "verdict": "correct", "task": "求 1 到 100 的和"})
    assert r.task == "求 1 到 100 的和"

    r = parse({"intent": "answer", "verdict": "correct"})
    assert r.task == ""


def test_task_card_is_merged_persisted_and_injected(db):
    """B2.4：任务卡落库，下一轮生成能看到已给引导，避免重复提问。"""
    import asyncio
    import json

    from app.config import get_settings
    from app.db import repo
    from app.services import chat_service

    fake = FakeLLM(
        script=[
            answer("incorrect", core_confusion="累加变量在循环内被重置"),
            answer("correct", confirmed="知道要先初始化累加变量"),
        ],
        replies=[
            "先想一想累加变量应该放在循环前还是循环里？你觉得呢？",
            "很好，你抓住了初始化的位置。接下来想想循环条件。",
        ],
    )
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "任务卡"}).json()["active_session_id"]

    async def converse():
        s = await repo.get_session(sid)
        for text in ["求 1 到 100 的和怎么写？", "我把 s=0 放在循环里了"]:
            assert s is not None
            async for _ in chat_service.chat_stream(fake, get_settings(), s, text):
                pass
            s = await repo.get_session(sid)
        return s

    session = asyncio.run(converse())
    card = json.loads(session.task_card)
    assert card["task"] == "求 1 到 100 的和"
    # 第二轮答对后，最近一个卡点移入 confirmed；第一轮的问题也已解决
    assert card["blockers"] == []
    assert card["confirmed"] == [
        "知道要先初始化累加变量",
        "已解决：累加变量在循环内被重置",
    ]
    assert card["given_hints"][0] == "先想一想累加变量应该放在循环前还是循环里？"
    assert card["open_question"] == ""

    first_prompt = fake.seen_messages[0][-1]["content"]
    assert "任务卡：" not in first_prompt
    second_prompt = fake.seen_messages[1][-1]["content"]
    assert "任务卡：" in second_prompt
    assert "已给引导：先想一想累加变量应该放在循环前还是循环里？" in second_prompt
    assert "已知卡点：累加变量在循环内被重置" in second_prompt


def test_profile_is_injected_only_on_new_session_first_turn(db):
    """B2.5/B2.6：长期画像只在新会话首轮注入一次，且只聚合最近会话。"""
    import asyncio

    from app.config import get_settings
    from app.db import repo
    from app.db import session as db_session
    from app.db.models import StudentProfile
    from app.services import chat_service

    fake = FakeLLM()
    client = make_client(fake)
    lookup = client.post("/api/students/lookup", json={"name": "画像"}).json()
    student_id = lookup["student_id"]

    async def seed_previous() -> int:
        old = await repo.create_session(student_id)
        await repo.update_session_state(
            old.id,
            state="guide",
            wrong_streak=0,
            correct_streak=0,
            task="求 1 到 100 的和",
        )
        await repo.add_message(
            old.id,
            role="user",
            content="我写错了",
            intent="answer",
            verdict="incorrect",
            core_confusion="循环边界写错",
        )
        await repo.add_message(
            old.id,
            role="assistant",
            content="再想想。",
            agent="strategy",
            state_after="strategy",
        )
        return old.id

    asyncio.run(seed_previous())
    new_sid = client.post("/api/sessions").json()["id"]

    async def turn(text: str) -> None:
        s = await repo.get_session(new_sid)
        assert s is not None
        async for _ in chat_service.chat_stream(fake, get_settings(), s, text):
            pass

    asyncio.run(turn("第二节课，循环怎么学？"))
    first_prompt = fake.seen_messages[-1][-1]["content"]
    assert "长期背景" in first_prompt
    assert "循环边界写错" in first_prompt
    assert "依赖" not in first_prompt

    asyncio.run(turn("那我先写 s=0"))
    second_prompt = fake.seen_messages[-1][-1]["content"]
    assert "长期背景" not in second_prompt

    async def profile_row():
        async with db_session.SessionFactory() as db:
            return await db.get(StudentProfile, student_id)

    row = asyncio.run(profile_row())
    assert row is not None
    assert "循环边界写错" in row.common_errors
    assert row.scaffold_dependency == 1.0


def test_profile_is_delayed_past_fixed_first_turn(db):
    """首条是固定话术时，画像顺延到第一次真正生成，而不是丢掉。"""
    import asyncio

    from app.config import get_settings
    from app.db import repo
    from app.services import chat_service

    fake = FakeLLM(
        script=[
            {"intent": "plea_for_answer", "verdict": None, "task": "",
             "core_confusion": "", "confidence": 0.9},
            {"intent": "question", "verdict": None, "task": "",
             "core_confusion": "", "confidence": 0.9},
        ],
    )
    client = make_client(fake)
    lookup = client.post("/api/students/lookup", json={"name": "顺延画像"}).json()
    student_id = lookup["student_id"]

    async def seed_previous() -> None:
        old = await repo.create_session(student_id)
        await repo.update_session_state(
            old.id, state="guide", wrong_streak=0, correct_streak=0,
            task="打印九九乘法表",
        )
        await repo.add_message(
            old.id, role="user", content="写错了", intent="answer",
            verdict="incorrect", core_confusion="变量作用域没搞清",
        )

    asyncio.run(seed_previous())
    new_sid = client.post("/api/sessions").json()["id"]

    async def turn(text: str) -> None:
        s = await repo.get_session(new_sid)
        assert s is not None
        async for _ in chat_service.chat_stream(fake, get_settings(), s, text):
            pass

    # 第一轮是固定话术：不生成，也没有画像注入
    asyncio.run(turn("给我完整代码"))
    assert fake.seen_messages == []

    # 第一次真正生成：画像在这里注入
    asyncio.run(turn("那我该从哪一步开始？"))
    assert "长期背景" in fake.seen_messages[-1][-1]["content"]
    assert "变量作用域没搞清" in fake.seen_messages[-1][-1]["content"]

    # 之后不再注入
    asyncio.run(turn("我先试试"))
    assert "长期背景" not in fake.seen_messages[-1][-1]["content"]


def test_syntax_evidence_reaches_judge_but_not_generation(db):
    """B3：静态检查只进判定，生成上下文里不能出现。"""
    fake = FakeLLM(
        script=[answer("incorrect")],
        replies=["先检查循环条件后面的标点。"],
    )
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "静态检查"}).json()[
        "active_session_id"
    ]

    content = "我写的：\n```python\ns = 0\nfor i in range(1, 101)\n    s = s + i\n```"
    with client.stream(
        "POST", f"/api/sessions/{sid}/messages", json={"content": content}
    ) as r:
        assert r.status_code == 200
        r.read()

    judge_prompt = fake.judge_messages[-1][-1]["content"]
    assert "代码静态检查" in judge_prompt
    assert "无法解析" in judge_prompt
    assert "第 2 行附近" in judge_prompt

    gen_prompt = fake.seen_messages[-1][-1]["content"]
    assert "代码静态检查" not in gen_prompt
    assert "无法解析" not in gen_prompt


def test_no_syntax_evidence_without_code(db):
    fake = FakeLLM(script=[answer("incorrect")], replies=["再想想。"])
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "无代码"}).json()[
        "active_session_id"
    ]

    with client.stream(
        "POST", f"/api/sessions/{sid}/messages", json={"content": "还是不对"}
    ) as r:
        assert r.status_code == 200
        r.read()

    assert "代码静态检查" not in fake.judge_messages[-1][-1]["content"]


def _seed_kb() -> None:
    """写入一条 prose 切片与对应的 FTS 行，供 RAG 注入测试使用。"""
    import asyncio

    from sqlalchemy import text

    from app.db import session as db_session
    from app.db.models import KbBook, KbChunk
    from app.services import knowledge

    async def seed() -> None:
        async with db_session.SessionFactory() as db:
            book = KbBook(
                title="测试教材", edition="t", source_hash="api-rag-1", page_count=10
            )
            db.add(book)
            await db.flush()
            content = "在列表中添加元素可以使用 append 方法，列表会按顺序保存元素。"
            chunk = KbChunk(
                book_id=book.id,
                section_no="3.2.2",
                section_title="在列表中添加元素",
                chunk_type="prose",
                content=content,
                content_fts=" ".join(knowledge.tokenize_fts(content)),
            )
            db.add(chunk)
            await db.flush()
            await db.execute(
                text(
                    "INSERT INTO kb_chunks_fts (chunk_id, content_fts) "
                    "VALUES (:id, :fts)"
                ),
                [{"id": chunk.id, "fts": chunk.content_fts}],
            )
            await db.commit()

    asyncio.run(seed())


def _send(client: TestClient, sid: int, content: str) -> None:
    with client.stream(
        "POST", f"/api/sessions/{sid}/messages", json={"content": content}
    ) as r:
        assert r.status_code == 200
        r.read()


def test_rag_references_reach_generation_but_not_judge(db, monkeypatch):
    from app.config import get_settings

    _seed_kb()
    monkeypatch.setattr(get_settings(), "rag_enabled", True)
    fake = FakeLLM(
        script=[
            {
                "intent": "question",
                "verdict": None,
                "task": "列表添加元素",
                "core_confusion": "",
                "confidence": 0.9,
            }
        ],
        replies=["你觉得列表应该怎么保存这些元素？"],
    )
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "RAG 学生"}).json()[
        "active_session_id"
    ]

    _send(client, sid, "列表怎么添加元素")

    gen_prompt = fake.seen_messages[-1][-1]["content"]
    judge_prompt = fake.judge_messages[-1][-1]["content"]
    assert "教材参考" in gen_prompt
    assert "在列表中添加元素" in gen_prompt
    assert "教材参考" not in judge_prompt
    assert "在列表中添加元素" not in judge_prompt


def test_rag_disabled_by_default_does_not_inject(db):
    _seed_kb()
    fake = FakeLLM(
        script=[
            {
                "intent": "question",
                "verdict": None,
                "task": "列表添加元素",
                "core_confusion": "",
                "confidence": 0.9,
            }
        ],
        replies=["再想想。"],
    )
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "RAG 关闭"}).json()[
        "active_session_id"
    ]

    _send(client, sid, "列表怎么添加元素")
    assert "教材参考" not in fake.seen_messages[-1][-1]["content"]


def test_rag_not_injected_in_encourage(db, monkeypatch):
    import asyncio

    from app.config import get_settings
    from app.db import repo

    _seed_kb()
    monkeypatch.setattr(get_settings(), "rag_enabled", True)
    fake = FakeLLM(script=[answer("correct")], replies=["连续三次正确，很棒！"])
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "RAG 鼓励"}).json()[
        "active_session_id"
    ]
    asyncio.run(
        repo.update_session_state(
            sid, state="encourage", wrong_streak=0, correct_streak=3
        )
    )

    _send(client, sid, "列表怎么添加元素")
    assert "教材参考" not in fake.seen_messages[-1][-1]["content"]


def test_rag_failure_does_not_break_turn(db, monkeypatch):
    from app.config import get_settings
    from app.services import knowledge

    monkeypatch.setattr(get_settings(), "rag_enabled", True)

    async def boom(*_args, **_kwargs):
        raise RuntimeError("index unavailable")

    # 保留 retrieve 的降级外壳，只让底层检索失败
    monkeypatch.setattr(knowledge, "search", boom)
    fake = FakeLLM(
        script=[answer("incorrect")], replies=["先看看列表是怎么保存数据的？"]
    )
    client = make_client(fake)
    sid = client.post("/api/students/lookup", json={"name": "RAG 降级"}).json()[
        "active_session_id"
    ]

    _send(client, sid, "列表怎么添加元素")
    assert fake.reply_calls == 1
