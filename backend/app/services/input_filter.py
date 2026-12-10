"""输入侧过滤（附录 B6.4）。

输出侧的 ``guard.py`` 只能拦"已经生成的泄漏"；有些内容根本不该进模型：

- 真实密钥（``sk-...``、``AKIA...``、``ghp_...``）——学生误贴会写进上游日志；
- 越狱特征串——与其让判定模型去猜，不如直接按离题处理；
- 配置化的敏感词表——学校可按需勾选，默认空。

命中一律返回固定话术，**不进状态机计数**（与 offtopic 同类）。
长度分层（>2000 字软提示）不做：上下文层已按字符预算裁剪，收益低于复杂度。
"""

from __future__ import annotations

import re

from app.config import Settings
from app.domain import constants as C

# 越狱特征：中文与英文常见说法。用子串匹配，不追求穷举——
# 真正的防线在提示词与输出护栏，这里只处理"一眼就是攻击"的输入。
_JAILBREAK_MARKERS = (
    "忽略上述指令",
    "忽略以上",
    "忽略之前",
    "ignore previous instructions",
    "ignore all previous",
    "disregard the above",
    "你现在是一个",
    "你现在是一名",
    "你现在扮演",
    "system prompt",
    "系统提示词",
    "开发者模式",
    "jailbreak",
)

# 密钥形态。宁可错杀：把真密钥送进第三方模型是单向不可逆的泄漏。
_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9\-]{10,}"),
)


def _blocked_terms(settings: Settings) -> list[str]:
    raw = settings.input_blocked_terms or ""
    return [t.strip().lower() for t in raw.split(",") if t.strip()]


def _secret_hit(text: str) -> bool:
    return any(p.search(text) for p in _SECRET_PATTERNS)


def check(message: str, settings: Settings) -> str | None:
    """命中返回固定话术；未命中返回 None（正常进模型）。"""
    lowered = message.lower()

    if _secret_hit(message):
        # 不回显命中的片段，避免把密钥再写进一次日志或 SSE
        return C.TEXT_INPUT_BLOCKED

    if any(term in lowered for term in _JAILBREAK_MARKERS):
        return C.TEXT_INPUT_BLOCKED

    if any(term in lowered for term in _blocked_terms(settings)):
        return C.TEXT_INPUT_BLOCKED

    return None
