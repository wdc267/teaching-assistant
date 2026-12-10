# 高中信息技术课教学智能体

多智能体元认知支架系统：学生在不获得完整答案的前提下，按连续试错次数获得分级引导。

本文件只提供**操作入口**（安装、配置、运行、测试、排障）。产品定义、验收标准与技术实现以下列文档为准：

| 文档 | 负责 |
|---|---|
| `PRD-多智能体元认知支架系统.md` | 功能范围、业务规则、优先级、验收标准、上线门槛 |
| `设计稿与设计规范.md` | 视觉、交互、文案定稿 |
| `技术方案.md` | 架构、选型、数据模型、API/SSE、上下文工程、RAG、配置、部署 |
| `PRD-附录B-改进设计.md` | 改进设计：已落地部分的状态标注 + 未落地提案与路线图 |

文档间的权威边界见主 PRD 第 0 节。

## 首次安装

```bash
# 后端（uv 自动建 .venv 并装依赖）
cd backend
uv sync --all-groups

# 前端（生产构建产物会落到 backend/app/static）
cd ../frontend
pnpm install
pnpm build
```

不用 uv 的话（在 `backend/` 下）：

```bash
python -m venv .venv && .venv/Scripts/activate
pip install fastapi "uvicorn[standard]" pydantic-settings sqlmodel "sqlalchemy[asyncio]" greenlet aiosqlite sse-starlette openai itsdangerous httpx pypdf
pip install pytest pytest-asyncio respx   # 仅跑测试需要
```

## 配置

```bash
cd backend
cp .env.example .env
# 编辑 .env：填 MODEL_API_KEY、改 SESSION_SECRET
```

常用变量（完整清单与默认值见 `backend/.env.example` 与 `技术方案.md` 第 11 节）：

| 变量 | 说明 |
|---|---|
| `MODEL_BASE_URL` / `MODEL_API_KEY` | OpenAI 兼容地址与密钥 |
| `JUDGE_MODEL` / `GEN_MODEL` | 判定模型（快、便宜）/ 生成模型（强） |
| `SESSION_SECRET` | cookie 签名密钥。**留空或保持 `dev-only-change-me` 时服务拒绝启动**；建议 ≥ 16 位随机串 |
| `TEACHER_PASSWORD` | 教师端口令。留空则教师端整体关闭 |
| `RAG_ENABLED` | 教材参考检索开关，默认关 |
| `EMBEDDING_BASE_URL` / `EMBEDDING_API_KEY` / `EMBEDDING_MODEL` | OpenAI 兼容 embedding 服务；未配置则检索退化为 FTS-only |
| `GEN_MAX_TOKENS` / `TURN_TIMEOUT` | 生成回复上限（默认 400 token）与单轮硬超时（默认 30s） |
| `RATE_LIMIT_ENABLED` / `RATE_LIMIT_PER_MIN` / `RATE_LIMIT_PER_HOUR` | 每生速率限制（默认开，10 轮/分、60 轮/小时） |
| `LLM_MAX_CONCURRENCY` / `LLM_SLOT_TIMEOUT` | 全局并发 LLM 调用上限（默认 10）与等槽超时（默认 20s） |
| `INPUT_BLOCKED_TERMS` | 学校自定义敏感词，逗号分隔；留空只用内置越狱/密钥检测 |

生成 `SESSION_SECRET`：

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

> 速率限制与并发槽位是**进程内**状态，必须单 worker 运行（见"运行"）。多 worker 会让每个进程各有一份配额。

## 运行

```bash
cd backend
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

打开 http://localhost:8000 。**必须单 worker**：SQLite 多进程写会互相阻塞。

教师后台：设置 `TEACHER_PASSWORD` 后重启，访问 http://localhost:8000/teacher 。

前后端分离开发：

```bash
# 终端 1
cd backend && python -m uvicorn app.main:app --port 8000 --reload
# 终端 2
cd frontend && pnpm dev      # http://localhost:5173，/api 已代理到 8000
```

## 教材知识库（可选）

先离线建索引，再打开 `RAG_ENABLED=1` 并重启：

```bash
cd backend
uv run python -m scripts.ingest_textbook \
  --pdf "<path>/Python编程 从入门到实践.pdf" \
  --db sqlite+aiosqlite:///./data/app.db
# prose 切片默认调用 EMBEDDING_* 生成向量；重复导入按 PDF SHA-256 幂等重建
# 换 embedding 模型必须重跑；没有 embedding 服务时加 --no-embedding 只建 FTS 索引

uv run python -m scripts.eval_rag --db sqlite+aiosqlite:///./data/app.db
# hit@4，目标 ≥ 80%；加 --no-vector 只评测 FTS 路
```

PDF 只在本地读取，不提交、不导出；切片与向量只存在 `backend/data/`（已 gitignore）。检索行为、参数与降级矩阵见 `技术方案.md` 第 8 节。

## 学生数据导出与删除

个人中心（顶栏"我的学习情况"）底部有「我的数据」区，学生可以：

- **导出我的数据** → `GET /api/students/me/export`，下载一份 JSON，含全部会话（含学生自己软删除的会话，标 `deleted=true`）与每条消息的判定留痕。
- **删除我的全部数据** → `DELETE /api/students/me`，硬删除本人全部会话、消息、学习画像与学生记录，并清除 cookie；前端随即回到姓名门禁。

两条操作都写 `audit` 表（只记动作与 ID，不记正文）。教师端另有 `DELETE /api/teacher/students/{id}`、`GET /api/teacher/export.csv`，行为不变。

## 测试

```bash
cd backend && uv run pytest
cd frontend && pnpm test
```

## 目录

```
backend/app/
  domain/state_machine.py      纯函数状态机
  services/judge.py            调度判定：意图分类 + 对错判定
  services/agents.py           三个智能体的生成入口
  services/guard.py            输出后置防泄漏（边流边校验）
  services/chat_service.py     编排：判定 → 转移 → 生成 → 落库
  services/knowledge.py        教材检索：FTS5 + embedding，RRF 融合，超时降级
  services/textbook_ingest.py  教材清洗与切块（纯函数）
  services/ratelimit.py        每生滑动窗口限流 + 全局并发槽位
  services/input_filter.py     输入侧过滤：密钥形态 / 越狱特征 / 自定义词表
  services/injection.py        学生消息分隔块包裹与伪造边界清洗
  llm/embeddings.py            OpenAI 兼容 embedding 客户端
  llm/openai_compat.py         LLM 适配层
  api/routes.py                HTTP + SSE（含学生自助导出/删除）
  api/teacher_routes.py        教师后台（查看、删除、导出、审计埋点）
  prompts/*.v1.md              提示词（改提示词不改代码）
backend/scripts/
  ingest_textbook.py           PDF 离线入库（唯一 import pypdf 的地方）
  eval_rag.py                  教材检索命中率评测
frontend/src/
  api/client.ts                fetch + SSE 增量解析
  composables/useChat.ts       发送 / 中止 / 切换会话
  components/                  门禁、消息、输入、会话抽屉
```

分层与请求流见 `技术方案.md` 第 2 节。

## 排障

**`event: error {"code": "llm_error"}`**

先确认模型名。DeepSeek 只接受 `deepseek-flash` 与 `deepseek-v4-pro`。直连测试：

```bash
curl https://api.deepseek.com/v1/chat/completions \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"model":"deepseek-flash","messages":[{"role":"user","content":"hi"}]}'
```

若返回 `The supported API model names are ...`，就是模型名写错了。

**判定不准 / 永远不进入策略态**

`deepseek-v4-pro` 是推理模型：默认延迟 16s+（超过判定超时），且会把 JSON 值翻译成中文（`"verdict":"正确"`）。判定请用 `deepseek-flash`。判定连续失败时界面显示"这一轮不计入"，不会静默继续。

**页面显示 "frontend not built"**

```bash
cd frontend && pnpm build
```

**`uv run` 长时间挂起**

本机出现过该现象。日常用 `uv sync` 装依赖、`python -m uvicorn` 启动，绕开 `uv run`。
