from __future__ import annotations

import logging
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

# 开发占位值。上线前必须替换，否则任何人都能伪造任意学生 cookie（PRD G1）。
DEFAULT_SESSION_SECRET = "dev-only-change-me"

# 低于该长度视为"可被猜到"的弱密钥，只告警不拒绝启动。
_MIN_SECRET_LEN = 16


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # LLM
    model_base_url: str = "https://api.deepseek.com/v1"
    model_api_key: str = ""
    judge_model: str = "deepseek-chat"
    gen_model: str = "deepseek-chat"
    judge_temperature: float = 0.0
    gen_temperature: float = 0.7
    judge_timeout: float = 8.0
    gen_timeout: float = 60.0
    judge_max_tokens: int = 400
    # 引导语本就短；不设上限时单条回复可能失控（附录 B6.6）
    gen_max_tokens: int | None = 400
    summary_timeout: float = 15.0
    summary_max_tokens: int = 600
    # 单轮硬超时：判定 + 生成 + 护栏重写全部计入
    turn_timeout: float = 30.0

    # 状态机
    wrong_threshold: int = 2
    correct_threshold: int = 3

    # 上下文（PRD 8.3）：字符预算 + 保底条数，取代原来的"最近 20 条"
    context_char_budget: int = 12000
    context_keep_min_messages: int = 8
    summary_min_new_messages: int = 10

    # 教材 RAG（附录 B4.6）。默认关闭；索引缺失/检索失败都不影响对话。
    rag_enabled: bool = False
    rag_source_pdf: str = ""
    rag_max_chars: int = 1200
    rag_top_k: int = 4
    rag_recall_k: int = 20
    # 整体检索上限；远程 embedding 留出时间，超时仍可退回 FTS
    rag_timeout_ms: int = 800
    rag_embed_timeout_ms: int = 500
    rag_chunk_chars: int = 600
    rag_chunk_overlap: int = 80
    rag_min_match_terms: int = 2
    rag_min_cosine: float = 0.35
    rag_rrf_k: int = 60

    # Embedding（OpenAI 兼容协议；DeepSeek 不提供，需单独配置）
    embedding_base_url: str = ""
    embedding_api_key: str = ""
    embedding_model: str = ""
    embedding_batch_size: int = 16
    embedding_timeout: float = 30.0

    # 存储
    database_url: str = "sqlite+aiosqlite:///./data/app.db"

    # 速率与并发（附录 B6.3）。进程内滑动窗口 + 信号量，不引 Redis。
    rate_limit_enabled: bool = True
    rate_limit_per_min: int = 10
    rate_limit_per_hour: int = 60
    llm_max_concurrency: int = 10
    llm_slot_timeout: float = 20.0

    # 输入侧过滤（附录 B6.4）。敏感词按逗号分隔，留空表示不启用词表。
    input_blocked_terms: str = ""

    # 会话
    session_secret: str = DEFAULT_SESSION_SECRET
    cookie_name: str = "ta_student"
    cookie_max_age: int = 60 * 60 * 24 * 30

    # 教师端。留空 = 整体关闭（避免误开放），设置后才启用 /api/teacher/*
    teacher_password: str = ""
    teacher_cookie_name: str = "ta_teacher"
    teacher_cookie_max_age: int = 60 * 60 * 12


@lru_cache
def get_settings() -> Settings:
    return Settings()


def ensure_secure_settings(settings: Settings) -> None:
    """启动自检（附录 B6.2 / PRD G1）。

    默认密钥是公开的：知道它的人可以签发任意 ``student_id`` 的 cookie，
    直接读到别人的全部对话。因此默认值必须**拒绝启动**，不能只告警。
    长度不足只告警——局域网演示环境里 16 位内的人类可读密钥仍然可用。

    独立成普通函数而不是写进 lifespan，是为了能单测：
    ``TestClient(app)`` 非上下文用法不会触发 lifespan。
    """
    secret = (settings.session_secret or "").strip()
    if not secret or secret == DEFAULT_SESSION_SECRET:
        raise RuntimeError(
            "SESSION_SECRET 仍是默认值（或为空），服务拒绝启动。"
            "请在 .env 中把它改成一个随机的长字符串，例如："
            "python -c \"import secrets; print(secrets.token_urlsafe(32))\""
        )
    if len(secret) < _MIN_SECRET_LEN:
        logger.warning(
            "SESSION_SECRET 只有 %s 个字符，建议至少 %s 个随机字符",
            len(secret),
            _MIN_SECRET_LEN,
        )
