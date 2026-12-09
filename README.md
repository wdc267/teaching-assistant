# 高中信息技术课教学智能体

多智能体元认知支架系统。学生在不获得完整答案的前提下，按"连续试错次数"获得分级引导。
产品定义见 `PRD-多智能体元认知支架系统.md`。

## 技术栈

- **后端** Python 3.12 + FastAPI + SQLModel + SQLite(WAL) + SSE
- **前端** Vue 3.5 + Vite + TypeScript + Tailwind（构建产物由后端同源托管）
- **模型** 任意 OpenAI 兼容接口（DeepSeek / Qwen / GLM / Moonshot / OpenAI）

## 首次安装

```bash
# 后端（uv 会自动建 .venv 并装依赖，第一次需下载 ~40 个包）
cd backend
uv sync --all-groups

# 前端（生产构建产物会落到 backend/app/static）
cd ../frontend
pnpm install
pnpm build
```

没用 uv 的话：`python -m venv .venv && .venv/Scripts/activate && pip install fastapi "uvicorn[standard]" pydantic-settings sqlmodel "sqlalchemy[asyncio]" greenlet aiosqlite sse-starlette openai itsdangerous httpx pytest pytest-asyncio`

## 配置

```bash
cd backend
cp .env.example .env
# 编辑 .env：填 MODEL_API_KEY、改 SESSION_SECRET
```

关键项：

| 变量 | 说明 |
|---|---|
| `MODEL_BASE_URL` / `MODEL_API_KEY` | OpenAI 兼容地址与密钥 |
| `JUDGE_MODEL` | 判定用模型（便宜快即可） |
| `GEN_MODEL` | 生成用模型（建议强模型） |
| `WRONG_THRESHOLD` | 连续错误几次升级到策略智能体，默认 2 |
| `CORRECT_THRESHOLD` | 连续正确几次进入鼓励态，默认 3 |
| `DATABASE_URL` | 默认 `sqlite+aiosqlite:///./data/app.db` |
| `TEACHER_PASSWORD` | 教师端口令。**留空则教师端整体关闭** |

## 运行

```bash
cd backend
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

打开 http://localhost:8000 。**必须单 worker**：SQLite 多进程写会互相阻塞。

教师管理后台：在 `.env` 设置 `TEACHER_PASSWORD` 后重启，访问 http://localhost:8000/teacher 。

- 独立的 `ta_teacher` cookie，与学生 cookie 不同 salt，互不通用
- 可见班级学生列表、每生状态机状态与计数、已软删除会话、逐轮判定留痕
- 提供会话/整生数据的**硬删除**（学生端只有软删除）
- `?anonymize=1` 导出脱敏 CSV（姓名换哈希），供教研使用
- 未设置口令时 `/api/teacher/*` 返回 503，`/teacher` 显示"未启用"

开发时前后端分离：

```bash
# 终端 1
cd backend && python -m uvicorn app.main:app --port 8000 --reload
# 终端 2
cd frontend && pnpm dev      # http://localhost:5173，/api 已代理到 8000
```

## 测试

```bash
cd backend && python -m pytest            # 88 项
cd frontend && pnpm test                  # SSE 解析器
```

## 目录

```
backend/app/
  domain/state_machine.py   纯函数状态机（零依赖，全部单测覆盖）
  services/judge.py         调度判定：意图分类 + 对错判定
  services/agents.py        三个智能体的生成入口
  services/guard.py         输出后置防泄漏（边流边校验）
  services/chat_service.py  编排：判定 → 转移 → 生成 → 落库
  api/routes.py             HTTP + SSE
  prompts/*.v1.md           提示词（改提示词不改代码）
  llm/openai_compat.py      LLM 适配层
frontend/src/
  api/client.ts             fetch + SSE 增量解析
  composables/useChat.ts    发送 / 中止 / 切换会话
  components/               门禁、消息、输入、会话抽屉
```

## 行为要点

- 状态由**代码**计算，LLM 只提供 `intent` / `verdict` / `task`，不参与状态决策。
- 连续答对达到 `CORRECT_THRESHOLD`（默认 3 次）即进入鼓励态，**不设独立反思环节**。
- `uncertain` 不计数：宁可漏判，不可把学生误推进高强度干预。
- 界面不展示当前支架类型和错误计数，学生不应感知"被升级/降级"。
- 固定话术（索要答案、离题、未输入姓名）直接由代码返回，零模型调用。
- 流式过程中边输出边做防泄漏检测，命中即发 `reset` 事件清空气泡并重写一次。
- 同一会话的整轮处理按 `session_id` 串行（进程内锁），并发消息不会丢失计数。
- 摘要走纯文本通道；模型摘要失败时降级为抽取式压缩，不会静默丢历史。
- 每轮判定的 `core_confusion` 随消息落库，可按时间回溯卡点迁移。
- 学生删除会话是**软删除**：置 `sessions.deleted_at`，列表与详情不再可见，数据仍留在库中；真正的清除只由教师端执行。
- 个人中心只展示正向指标（提问次数、练习题目数、学习天数、对话数），不暴露状态机计数。
- 旧库升级：`init_db()` 启动时自动补列（`sessions.task`、`messages.core_confusion`），无需删库。

## 常见问题

**`event: error {"code": "llm_error"}`**

先确认模型名。DeepSeek 只接受 `deepseek-flash` 与 `deepseek-v4-pro`。
直连测试：

```bash
curl https://api.deepseek.com/v1/chat/completions \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"model":"deepseek-flash","messages":[{"role":"user","content":"hi"}]}'
```

若返回 `The supported API model names are ...`，就是模型名写错了。

**判定不准 / 永远不进入策略态**

`deepseek-v4-pro` 是推理模型：默认延迟 16s+（超过判定超时），且会把 JSON 值
翻译成中文（`"verdict":"正确"`）。判定请用 `deepseek-flash`。
若判定连续失败，界面会显示"这一轮不计入"，而不是静默继续。

**页面显示 "frontend not built"**

```bash
cd frontend && pnpm build
```

## 已知限制

- 身份仅凭姓名，无密码；知道姓名可查看该生历史（PRD 8.1 已记录）。
- 未接入教师端；教研需要时先走库内导出。
- 未成年人数据合规需学校书面确认（PRD 13.4）。
