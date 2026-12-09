"""静态语法检查（附录 B3 的降级实现）。

只解析，不执行：用 ``ast.parse`` 判断学生消息中的 Python 代码能否被解析。
检查结果只注入判定提示词，绝不进入生成上下文。

这不是 B3.2 的 run_code：它不能验证逻辑或输出，也不需要沙箱。
"""

from __future__ import annotations

import ast
import re
import textwrap
from dataclasses import dataclass

MAX_BLOCKS = 3
MAX_CODE_CHARS = 6000
MAX_ERROR_CHARS = 80

# 围栏代码块：``` 或 ~~~，支持空语言标记与 python/py/python3/py3。
_FENCE_RE = re.compile(
    r"(?ms)^[ \t]*(```|~~~)[ \t]*(?P<lang>[A-Za-z0-9_+-]*)[ \t]*\r?\n"
    r"(?P<code>.*?)"
    r"^[ \t]*\1[ \t]*$"
)
_PY_LANGS = {"", "python", "py", "python3", "py3"}

_CJK_RE = re.compile(r"[㐀-鿿豈-﫿]")
_CODE_START_RE = re.compile(
    r"^(?:for|while|if|elif|else|def|class|try|except|finally|with|return|"
    r"import|from|print|input)\b"
)
# 赋值但不是比较：x = 1 / x += 1；排除 == / != / <= / >=。
_ASSIGN_RE = re.compile(r"^[A-Za-z_]\w*\s*(?:\+=|-=|\*=|/=|//=|%=|=)(?!=)")


@dataclass(frozen=True, slots=True)
class SyntaxCheck:
    block: int
    ok: bool
    line: int | None = None
    error: str = ""
    skipped: bool = False


@dataclass(frozen=True, slots=True)
class SyntaxReport:
    checks: tuple[SyntaxCheck, ...] = ()
    omitted: int = 0


@dataclass(frozen=True, slots=True)
class _Candidate:
    code: str


def _fenced_candidates(message: str) -> list[_Candidate]:
    candidates: list[_Candidate] = []
    for match in _FENCE_RE.finditer(message):
        lang = match.group("lang").strip().lower()
        if lang not in _PY_LANGS:
            continue
        candidates.append(_Candidate(code=match.group("code")))
    return candidates


def _is_code_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return False

    # 行内注释只影响说明文字，不应该把一行代码排除出代码块。
    # （# 出现在字符串里时判断会偏保守，但只影响分块，不影响是否执行。）
    code_part = stripped.split("#", 1)[0].strip()
    if not code_part:
        return True  # 纯注释行：留在代码块里，保持 for/def 与缩进体连续

    if line[:1] in (" ", "\t"):
        # 缩进本身就是代码信号；带中文的字符串字面量也要保留。
        if any(ch in code_part for ch in "()=:[]{}"):
            return True
        return not _CJK_RE.search(code_part)

    if _CJK_RE.search(code_part):
        return False
    return bool(_CODE_START_RE.match(code_part) or _ASSIGN_RE.match(code_part))


def _loose_candidates(message: str) -> list[_Candidate]:
    """从没有围栏的消息里提取连续代码行。

    规则偏保守：未缩进的含中文行不算代码，单行只接受关键字/print/input 开头。
    宁可漏检，也不要把散文里的片段误报成语法错误。
    """
    runs: list[list[str]] = []
    current: list[str] = []
    for line in message.splitlines():
        if _is_code_line(line):
            current.append(line)
        elif not line.strip() and current:
            current.append(line)  # 代码块内部允许空行
        else:
            if current:
                runs.append(current)
                current = []
    if current:
        runs.append(current)

    candidates: list[_Candidate] = []
    for run in runs:
        while run and not run[0].strip():
            run.pop(0)
        while run and not run[-1].strip():
            run.pop()
        if not run:
            continue
        # 首行缩进说明只截到了代码片段（循环体/函数体），单独解析必然误报。
        if run[0][:1] in (" ", "\t"):
            continue
        if len(run) == 1 and not _CODE_START_RE.match(run[0].strip()):
            continue
        candidates.append(_Candidate(code="\n".join(run)))
    return candidates


def _parse(code: str) -> tuple[bool, int | None, str, bool]:
    """返回 (ok, line, error, skipped)。任何异常都不得影响主流程。"""
    try:
        ast.parse(code)
        return True, None, "", False
    except SyntaxError as exc:
        line = exc.lineno if isinstance(exc.lineno, int) and exc.lineno > 0 else None
        # 只取 msg，绝不回显 exc.text（源码行）。
        error = " ".join(str(exc.msg or "").split())[:MAX_ERROR_CHARS]
        return False, line, error, False
    except (ValueError, MemoryError, RecursionError):
        # 空字节、解析器资源异常等：降级为"未检查"
        return False, None, "", True
    except Exception:  # noqa: BLE001 - 可选证据，绝不能让判定崩溃
        return False, None, "", True


def check_message(message: str) -> SyntaxReport:
    if not message or not message.strip():
        return SyntaxReport()

    # 出现了围栏（哪怕是非 Python 语言）就只信围栏内容，
    # 不再把围栏里的文本当无围栏代码二次检查。
    has_fence = bool(_FENCE_RE.search(message))
    candidates = _fenced_candidates(message) if has_fence else _loose_candidates(message)
    if not candidates:
        return SyntaxReport()

    checks: list[SyntaxCheck] = []
    block = 0
    for candidate in candidates[:MAX_BLOCKS]:
        code = textwrap.dedent(candidate.code).strip("\n")
        if not code.strip():
            continue
        block += 1
        if len(code) > MAX_CODE_CHARS:
            checks.append(SyntaxCheck(block=block, ok=False, skipped=True))
            continue
        ok, line, error, skipped = _parse(code)
        checks.append(
            SyntaxCheck(
                block=block, ok=ok, line=line, error=error, skipped=skipped
            )
        )

    return SyntaxReport(
        checks=tuple(checks), omitted=max(0, len(candidates) - MAX_BLOCKS)
    )


def render_checks(report: SyntaxReport) -> str:
    """渲染成判定 prompt 的一小段；没有检查结果时返回空串。"""
    lines: list[str] = []
    for item in report.checks:
        if item.skipped:
            lines.append(f"第 {item.block} 段代码：未检查（过长或无法解析）")
        elif item.ok:
            lines.append(f"第 {item.block} 段代码：语法正确")
        else:
            where = f"第 {item.line} 行附近" if item.line else "代码中"
            suffix = f"（{item.error}）" if item.error else ""
            lines.append(f"第 {item.block} 段代码：{where}无法解析{suffix}")
    if report.omitted:
        lines.append(f"（另有 {report.omitted} 段代码未检查）")
    return "\n".join(lines)
