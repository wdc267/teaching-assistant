from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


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
    gen_max_tokens: int | None = None
    summary_timeout: float = 15.0
    summary_max_tokens: int = 600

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

    # 会话
    session_secret: str = "dev-only-change-me"
    cookie_name: str = "ta_student"
    cookie_max_age: int = 60 * 60 * 24 * 30

    # 教师端。留空 = 整体关闭（避免误开放），设置后才启用 /api/teacher/*
    teacher_password: str = ""
    teacher_cookie_name: str = "ta_teacher"
    teacher_cookie_max_age: int = 60 * 60 * 12


@lru_cache
def get_settings() -> Settings:
    return Settings()
