"""附录 B5.2 / B5.3：学生自助导出与删除、用量落库。"""

from __future__ import annotations

import asyncio
import json

from tests.test_api import FakeLLM, answer, make_client


def _seed(client, name: str, texts: tuple[str, ...]) -> int:
    sid = client.post("/api/students/lookup", json={"name": name}).json()["active_session_id"]
    for text in texts:
        with client.stream("POST", f"/api/sessions/{sid}/messages", json={"content": text}) as r:
            r.read()
    return sid


def test_export_me_returns_full_json(db):
    fake = FakeLLM(script=[answer("incorrect"), answer("correct")],
                   replies=["再想想。", "很好。"])
    client = make_client(fake)
    sid = _seed(client, "导出生", ("错1", "对1"))

    r = client.get("/api/students/me/export")
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]

    data = r.json()
    assert data["student"]["name"] == "导出生"
    assert len(data["sessions"]) == 1
    session = data["sessions"][0]
    assert session["session_id"] == sid
    assert session["deleted"] is False
    # 每轮两条消息（学生 + 助手），判定留痕齐全
    assert len(session["messages"]) == 4
    assert {m["role"] for m in session["messages"]} == {"user", "assistant"}
    assert any(m["verdict"] == "incorrect" for m in session["messages"])


def test_export_includes_soft_deleted_sessions(db):
    """学生自己删掉的会话仍是他的数据，导出必须带上（带 deleted 标记）。"""
    client = make_client(FakeLLM(script=[answer("incorrect")], replies=["再想想。"]))
    sid = _seed(client, "软删生", ("错1",))
    assert client.delete(f"/api/sessions/{sid}").status_code == 204

    data = client.get("/api/students/me/export").json()
    assert len(data["sessions"]) == 1
    assert data["sessions"][0]["deleted"] is True
    assert data["sessions"][0]["deleted_at"] is not None


def test_delete_me_removes_everything_and_clears_cookie(db):
    from app.db import repo

    client = make_client(FakeLLM(script=[answer("incorrect")], replies=["再想想。"]))
    sid = _seed(client, "删号生", ("错1",))
    student_id = client.get("/api/me").json()["student_id"]
    assert client.delete(f"/api/sessions/{sid}").status_code == 204  # 先软删一条

    r = client.delete("/api/students/me")
    assert r.status_code == 204
    # cookie 被清掉：后续请求一律 401
    assert client.get("/api/me").status_code == 401
    assert client.get(f"/api/sessions/{sid}").status_code == 401

    # 库里不留任何残留
    assert asyncio.run(repo.get_student(student_id)) is None
    assert asyncio.run(repo.get_session(sid)) is None

    from sqlalchemy import text

    from app.db import session as db_session

    async def counts() -> tuple[int, int, int]:
        async with db_session.SessionFactory() as db:
            students = (await db.execute(text("SELECT COUNT(*) FROM students"))).scalar()
            sessions = (await db.execute(text("SELECT COUNT(*) FROM sessions"))).scalar()
            messages = (await db.execute(text("SELECT COUNT(*) FROM messages"))).scalar()
            return int(students), int(sessions), int(messages)

    assert asyncio.run(counts()) == (0, 0, 0)


def test_delete_me_only_affects_self(db):
    a = make_client(FakeLLM(script=[answer("incorrect")], replies=["再想想。"]))
    _seed(a, "甲同学", ("错1",))
    a_id = a.get("/api/me").json()["student_id"]

    b = make_client(FakeLLM(script=[answer("incorrect")], replies=["再想想。"]))
    _seed(b, "乙同学", ("错1",))
    b_id = b.get("/api/me").json()["student_id"]

    assert a.delete("/api/students/me").status_code == 204

    from app.db import repo

    assert asyncio.run(repo.get_student(a_id)) is None
    assert asyncio.run(repo.get_student(b_id)) is not None


def test_export_and_delete_require_login(db):
    client = make_client(FakeLLM())
    assert client.get("/api/students/me/export").status_code == 401
    assert client.delete("/api/students/me").status_code == 401


# ---------- B5.3 用量记录 ----------
def test_usage_is_recorded_on_assistant_message(db):
    client = make_client(FakeLLM(script=[answer("incorrect")], replies=["再想想。"]))
    sid = _seed(client, "用量生", ("错1",))

    from app.db import repo

    msgs = asyncio.run(repo.list_messages(sid))
    assistant = [m for m in msgs if m.role == "assistant"]
    assert len(assistant) == 1
    usage = json.loads(assistant[0].usage_json or "{}")
    assert usage["model"]  # 由模型适配层回填，具体名字取决于配置
    assert usage["calls"] == 1
    assert usage["prompt_tokens"] == 100
    assert usage["completion_tokens"] == 20

    # 学生消息不记用量
    user = [m for m in msgs if m.role == "user"]
    assert user[0].usage_json is None


def test_usage_accumulates_across_guard_rewrite(db):
    """护栏重写会让同一轮调两次生成，calls 与 token 都要累加。"""
    from tests.test_api import LeakyLLM

    fake = LeakyLLM(script=[answer("incorrect")])
    client = make_client(fake)
    sid = _seed(client, "重写生", ("不会写",))
    assert fake.calls == 2

    from app.db import repo

    msgs = asyncio.run(repo.list_messages(sid))
    assistant = [m for m in msgs if m.role == "assistant"]
    usage = json.loads(assistant[-1].usage_json or "{}")
    assert usage["calls"] == 2


def test_fixed_text_turn_has_no_usage(db):
    """固定话术轮不调生成模型，用量为空。"""
    from app.db import repo

    fake = FakeLLM(script=[{"intent": "plea_for_answer", "verdict": None, "task": "",
                            "core_confusion": "", "confidence": 0.9}])
    client = make_client(fake)
    sid = _seed(client, "索要答案", ("给我完整代码",))

    msgs = asyncio.run(repo.list_messages(sid))
    assistant = [m for m in msgs if m.role == "assistant"]
    assert assistant[0].usage_json is None
