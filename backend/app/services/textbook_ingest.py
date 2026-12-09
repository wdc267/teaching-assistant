"""教材 PDF 的清洗与切块（附录 B4.6，纯函数，不依赖 pypdf）。

脚本负责读 PDF/书签；这里只处理已经按页抽出的文本，便于用合成文本做单测。
切块目标：概念解释（prose）可检索，代码/练习题/项目切片保留但不注入。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# 代码块整块保留；超长才截断
MAX_CODE_CHARS = 800
MIN_PROSE_CHARS = 20

_FOOTER_RE = re.compile(r"^\s*图灵社区会员.*$")
_HEADER_RE = re.compile(
    r"^\s*(?:"
    r"\d{1,3}\s+第\s*\d+\s*章.*"
    r"|第\s*\d+\s*章.*\s+\d{1,3}"
    r"|\d+\.\d+(?:\.\d+)?\s+\S.*\s+\d{1,3}"
    r")\s*$"
)
_PUA_RE = re.compile(r"[-�]")
_BARE_INT_RE = re.compile(r"^\s*(\d{1,2})\s*$")
_CJK_RE = re.compile(r"[㐀-䶿一-鿿豈-﫿]")

_CODE_START_RE = re.compile(
    r"^(?:>>>|\.\.\.|def\s|class\s|for\s|while\s|if\s|elif\s|else\s*:|"
    r"try\s*:|except\b|finally\s*:|with\s|return\b|import\s|from\s|"
    r"print\s*\(|input\s*\()"
)
_ASSIGN_RE = re.compile(r"^[A-Za-z_]\w*\s*(?:\+=|-=|\*=|/=|//=|%=|=)(?!=)")
_SUBSCRIPT_ASSIGN_RE = re.compile(r"^[A-Za-z_]\w*\[[^\]]+\]\s*(?:\+=|-=|=)")
_METHOD_RE = re.compile(r"^[A-Za-z_]\w*\.[A-Za-z_]\w*\s*\(")
_CALL_RE = re.compile(r"^[A-Za-z_]\w*\s*\(")
_LITERAL_RE = re.compile(r"^[\[{\(].*[\]}\)]$")
_TRACEBACK_RE = re.compile(r"^Traceback \(most recent call last\):")
_FILENAME_RE = re.compile(r"^[A-Za-z_][\w.-]*\.py$")

_EXERCISE_MARKERS = ("动手试一试",)
_SENTENCE_END = "。！？；!?;\n"


@dataclass(frozen=True, slots=True)
class PageText:
    page: int  # 0-indexed
    text: str


@dataclass(frozen=True, slots=True)
class SectionSpec:
    part: str
    chapter: str
    section_no: str
    section_title: str
    page_start: int
    page_end: int  # inclusive


@dataclass(frozen=True, slots=True)
class SectionText:
    spec: SectionSpec
    content: str


@dataclass(frozen=True, slots=True)
class TextChunk:
    part: str
    chapter: str
    section_no: str
    section_title: str
    page_start: int
    page_end: int
    chunk_type: str  # prose | code | exercise | project
    content: str


def clean_page(text: str) -> str:
    """删除页眉、页脚、私有区字符与侧边行号列；保留缩进和空行。"""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace(" ", " ")
    text = _PUA_RE.sub("", text)

    lines: list[str] = []
    for raw in text.split("\n"):
        line = raw.rstrip()
        if _FOOTER_RE.match(line) or _HEADER_RE.match(line):
            continue
        lines.append(line)

    lines = _strip_side_numbers(lines)
    out = "\n".join(lines)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip("\n")


def _strip_side_numbers(lines: list[str]) -> list[str]:
    """删除成列的裸行号（1..20）。只删足够长且大致递增的连续段。"""
    out: list[str] = []
    i = 0
    while i < len(lines):
        if not _BARE_INT_RE.match(lines[i]):
            out.append(lines[i])
            i += 1
            continue

        j = i
        nums: list[int] = []
        while j < len(lines):
            m = _BARE_INT_RE.match(lines[j])
            if not m:
                break
            nums.append(int(m.group(1)))
            j += 1

        if len(nums) >= 6 and max(nums) <= 40:
            increases = sum(1 for a, b in zip(nums, nums[1:]) if b > a)
            if increases >= max(1, int((len(nums) - 1) * 0.6)):
                i = j  # 侧边行号列，整段丢弃
                continue

        out.extend(lines[i:j])
        i = j
    return out


def compute_page_ranges(specs: list[SectionSpec], page_count: int) -> list[SectionSpec]:
    """按下一个 ``x.y`` 的起始页补全 page_end（含该页，正文在标题处截断）。"""
    ordered = sorted(specs, key=lambda s: s.page_start)
    out: list[SectionSpec] = []
    for i, spec in enumerate(ordered):
        end = ordered[i + 1].page_start if i + 1 < len(ordered) else page_count - 1
        end = max(spec.page_start, min(end, page_count - 1))
        out.append(
            SectionSpec(
                part=spec.part,
                chapter=spec.chapter,
                section_no=spec.section_no,
                section_title=spec.section_title,
                page_start=spec.page_start,
                page_end=end,
            )
        )
    return out


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _heading_line_index(lines: list[str], spec: SectionSpec) -> int | None:
    target = _norm(spec.section_no + spec.section_title)
    if target:
        for i, line in enumerate(lines):
            if _norm(line).startswith(target):
                return i
    # 标题被断行/多空格时退回只认节号
    pat = re.compile(rf"^\s*{re.escape(spec.section_no)}(?![\d.])")
    for i, line in enumerate(lines):
        if pat.match(line):
            return i
    return None


def split_sections(pages: list[PageText], specs: list[SectionSpec]) -> list[SectionText]:
    """按书签锚点切出每节正文；找不到标题时退回整页。"""
    by_page = {p.page: clean_page(p.text) for p in pages}
    ordered = sorted(specs, key=lambda s: s.page_start)
    out: list[SectionText] = []

    for i, spec in enumerate(ordered):
        pieces: list[str] = []
        for page in range(spec.page_start, spec.page_end + 1):
            text = by_page.get(page)
            if not text:
                continue
            lines = text.split("\n")

            if page == spec.page_start:
                idx = _heading_line_index(lines, spec)
                if idx is not None:
                    lines = lines[idx + 1 :]

            if i + 1 < len(ordered) and ordered[i + 1].page_start == page:
                nxt = ordered[i + 1]
                idx = _heading_line_index(lines, nxt)
                if idx is not None:
                    lines = lines[:idx]

            chunk = "\n".join(lines).strip("\n")
            if chunk:
                pieces.append(chunk)

        out.append(SectionText(spec=spec, content="\n\n".join(pieces)))
    return out


def _is_code_line(line: str) -> bool:
    if not line.strip():
        return False
    stripped = line.strip()
    # 中文说明偶尔也会带一点缩进（列表项、续行），不能一律当代码
    has_cjk = bool(_CJK_RE.search(stripped))
    has_code_punct = bool(re.search(r"[()=:\[\]{}<>]", stripped))

    if line[:1] in (" ", "\t"):
        if has_cjk and not has_code_punct:
            return False
        return True
    if _FILENAME_RE.match(stripped) or _TRACEBACK_RE.match(stripped):
        return True
    if _LITERAL_RE.match(stripped):
        return not (has_cjk and not has_code_punct)
    if (
        _CODE_START_RE.match(stripped)
        or _ASSIGN_RE.match(stripped)
        or _SUBSCRIPT_ASSIGN_RE.match(stripped)
        or _METHOD_RE.match(stripped)
        or (not has_cjk and _CALL_RE.match(stripped))
    ):
        # 以关键字开头但整句是中文说明的，不算代码（如 "if 语句用于…"）
        if has_cjk and not has_code_punct:
            return False
        return True
    return False


def _split_blocks(text: str) -> list[tuple[bool, str]]:
    """按空行/代码属性切块，返回 (is_code, text)。"""
    blocks: list[tuple[bool, str]] = []
    current: list[str] = []
    current_code: bool | None = None

    def flush() -> None:
        nonlocal current, current_code
        if current:
            blocks.append((bool(current_code), "\n".join(current).strip("\n")))
        current = []
        current_code = None

    for line in text.split("\n"):
        if not line.strip():
            flush()
            continue
        is_code = _is_code_line(line)
        if current and is_code != current_code:
            flush()
        current.append(line)
        current_code = is_code
    flush()
    return [(code, body) for code, body in blocks if body.strip()]


def _split_long_text(text: str, limit: int) -> list[str]:
    """长段落按句末标点切到 ``limit`` 以内；找不到句末就硬切。"""
    pieces: list[str] = []
    rest = text.strip()
    while len(rest) > limit:
        cut = limit
        for i in range(limit, max(limit // 2, 1), -1):
            if rest[i - 1] in _SENTENCE_END:
                cut = i
                break
        pieces.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        pieces.append(rest)
    return pieces


def _truncate_code(code: str) -> str:
    if len(code) <= MAX_CODE_CHARS:
        return code
    return code[:MAX_CODE_CHARS].rstrip() + "\n（代码块已截断）"


def _is_project(section: SectionSpec) -> bool:
    return "项目" in section.part or "项目" in section.chapter


def _split_exercise(text: str) -> tuple[str, str]:
    """把「动手试一试」及其后的内容从正文中拆出来。"""
    lines = text.split("\n")
    for i, line in enumerate(lines):
        stripped = line.strip()
        if any(stripped.startswith(marker) for marker in _EXERCISE_MARKERS):
            return "\n".join(lines[:i]), "\n".join(lines[i:])
    return text, ""


def _merge_prose(
    pieces: list[str], *, chunk_chars: int, overlap: int, chunk_type: str,
    section: SectionSpec,
) -> list[TextChunk]:
    chunks: list[TextChunk] = []
    current = ""

    def emit() -> None:
        nonlocal current
        content = current.strip()
        current = ""
        if len(content) < MIN_PROSE_CHARS:
            return
        chunks.append(_make_chunk(section, chunk_type, content))

    for piece in pieces:
        piece = piece.strip()
        if not piece:
            continue
        for part in _split_long_text(piece, chunk_chars):
            if current and len(current) + len(part) + 2 > chunk_chars:
                tail = current[-overlap:] if overlap > 0 else ""
                emit()
                current = f"{tail}\n\n{part}" if tail else part
            else:
                current = f"{current}\n\n{part}" if current else part
    emit()
    return chunks


def _make_chunk(section: SectionSpec, chunk_type: str, content: str) -> TextChunk:
    return TextChunk(
        part=section.part,
        chapter=section.chapter,
        section_no=section.section_no,
        section_title=section.section_title,
        page_start=section.page_start,
        page_end=section.page_end,
        chunk_type=chunk_type,
        content=content,
    )


def chunk_section(
    section: SectionText,
    *,
    chunk_chars: int = 600,
    overlap: int = 80,
) -> list[TextChunk]:
    """一节正文 → 切片。代码块不与散文合并，练习题/项目单独标注。"""
    chunk_chars = max(100, chunk_chars)
    overlap = max(0, min(overlap, chunk_chars // 2))
    spec = section.spec
    if _is_project(spec):
        return _merge_prose(
            [section.content], chunk_chars=chunk_chars, overlap=0,
            chunk_type="project", section=spec,
        )

    context, exercise = _split_exercise(section.content)
    chunks: list[TextChunk] = []
    prose: list[str] = []

    def flush_prose() -> None:
        nonlocal prose
        if prose:
            chunks.extend(
                _merge_prose(
                    prose, chunk_chars=chunk_chars, overlap=overlap,
                    chunk_type="prose", section=spec,
                )
            )
            prose = []

    for is_code, block in _split_blocks(context):
        if is_code:
            flush_prose()
            code = _truncate_code(block.strip())
            if len(code) >= MIN_PROSE_CHARS:
                chunks.append(_make_chunk(spec, "code", code))
        else:
            prose.append(block)
    flush_prose()

    if exercise.strip():
        chunks.extend(
            _merge_prose(
                [exercise], chunk_chars=chunk_chars, overlap=0,
                chunk_type="exercise", section=spec,
            )
        )
    return chunks
