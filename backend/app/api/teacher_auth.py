from __future__ import annotations

import hashlib
import hmac
import time

from itsdangerous import BadSignature, URLSafeSerializer

from app.config import get_settings

_settings = get_settings()
# 与学生会话使用不同的 salt：即使两个 cookie 泄漏其一，也不能互换身份
_serializer = URLSafeSerializer(_settings.session_secret, salt="teacher-session")


def teacher_enabled() -> bool:
    """未配置口令时教师端整体关闭，而不是留一个空口令入口。"""
    return bool(_settings.teacher_password)


def check_password(raw: str) -> bool:
    expected = _settings.teacher_password
    if not expected:
        return False
    # 常量时间比较，避免按响应时间猜口令
    return hmac.compare_digest(raw.encode("utf-8"), expected.encode("utf-8"))


def sign_teacher_token() -> str:
    """载荷带签发时间，便于前端展示登录态与后续过期策略。"""
    return _serializer.dumps({"iat": int(time.time())})


def read_teacher_token(token: str | None) -> bool:
    if not token:
        return False
    try:
        value = _serializer.loads(token)
    except (BadSignature, ValueError, TypeError):
        return False
    if not isinstance(value, dict):
        return False
    issued_at = value.get("iat")
    if not isinstance(issued_at, int):
        return False
    # cookie 自身有 max_age，这里再兜一层：改配置后旧 cookie 不会无限期有效
    return time.time() - issued_at <= _settings.teacher_cookie_max_age


def anonymize(name: str) -> str:
    """脱敏导出用：姓名替换为不可逆短哈希（PRD 13.4）。"""
    digest = hashlib.sha256(f"{_settings.session_secret}:{name}".encode()).hexdigest()
    return f"stu_{digest[:10]}"
