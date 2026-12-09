"""教材知识库检索（附录 B4.6）。

FTS5 关键词召回 + embedding 向量召回，RRF 融合后取 Top-K。
- 只有 ``prose`` 切片会被检索和注入；代码、练习题、项目切片一律不返回。
- FTS 用字符 bigram，向量用 OpenAI 兼容 embedding 服务。
- 任一路失败都只降级：embedding 不可用时继续用 FTS 结果，
  整体检索失败/超时则本轮无参考，绝不影响对话。
"""

from __future__ import annotations

import array
import asyncio
import logging
import math
import operator
import re
from dataclasses import dataclass, replace

from app.config import Settings
from app.db import repo
from app.llm import embeddings

logger = logging.getLogger(__name__)

MAX_QUERY_PART_CHARS = 200
MAX_TERMS = 16

_CJK_RUN_RE = re.compile(r"[㐀-䶿一-鿿豈-﫿]+")
_ASCII_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{1,}")

# 高频虚词 bigram 对检索几乎没有区分度，查询与索引时都丢弃。
_STOP_TERMS = {
    "这个", "那个", "什么", "怎么", "怎样", "如何", "为什",
    "可以", "一下", "我的", "我们", "你们", "他们", "它们",
    "是不", "不是", "没有", "有没", "应该", "需要", "如果", "然后",
    "就是", "还是", "这样", "那样", "一个", "一些", "哪些", "哪个",
    "现在", "这里", "那里", "时候", "问题",
}


@dataclass(frozen=True, slots=True)
class Reference:
    section_no: str
    section_title: str
    content: str
    matched: int
    score: float
    chunk_id: int = 0
    cosine: float = 0.0


def tokenize_fts(text: str) -> list[str]:
    """CJK 连续串取字符 bigram（单字保留），ASCII 单词小写且长度 ≥2。

    纯数字不产出 token：页码与侧边行号即使在清洗中漏掉，也不会污染检索。
    """
    tokens: list[str] = []
    for run in _CJK_RUN_RE.findall(text or ""):
        if len(run) == 1:
            if run not in _STOP_TERMS:
                tokens.append(run)
            continue
        for i in range(len(run) - 1):
            token = run[i : i + 2]
            if token not in _STOP_TERMS:
                tokens.append(token)
    for word in _ASCII_WORD_RE.findall(text or ""):
        tokens.append(word.lower())
    return tokens


def query_terms(text: str, limit: int = MAX_TERMS) -> list[str]:
    """去重、保序，最多返回 ``limit`` 个查询 token。"""
    seen: set[str] = set()
    out: list[str] = []
    for token in tokenize_fts(text):
        if token in seen:
            continue
        seen.add(token)
        out.append(token)
        if len(out) >= limit:
            break
    return out


def build_match_query(terms: list[str]) -> str:
    """FTS5 MATCH 表达式。每个 token 加引号，避免被当成语法。"""
    return " OR ".join(f'"{t}"' for t in terms)


def build_query(message: str, task: str, core_confusion: str) -> str:
    """检索要回答的是「这轮在问什么」，不拼整段历史。"""
    parts = [
        (message or "").strip()[:MAX_QUERY_PART_CHARS],
        (task or "").strip()[:MAX_QUERY_PART_CHARS],
        (core_confusion or "").strip()[:MAX_QUERY_PART_CHARS],
    ]
    return " ".join(p for p in parts if p)


def normalize_vector(values) -> list[float]:  # type: ignore[no-untyped-def]
    """L2 归一化；零向量/非有限值原样返回（检索侧会丢弃）。"""
    arr = [float(x) for x in values]
    norm = math.sqrt(sum(x * x for x in arr))
    if norm > 0 and math.isfinite(norm):
        return [x / norm for x in arr]
    return arr


def pack_embedding(values) -> bytes:  # type: ignore[no-untyped-def]
    """入库格式：归一化 float32 BLOB。"""
    return array.array("f", normalize_vector(values)).tobytes()


def unpack_embedding(blob: bytes | memoryview) -> list[float]:
    raw = bytes(blob)
    if len(raw) % 4:
        raise ValueError("invalid embedding blob length")
    arr = array.array("f")
    arr.frombytes(raw)
    return arr.tolist()


def _dot(a: list[float], b: list[float]) -> float:
    return sum(map(operator.mul, a, b))


def _matched_count(terms: list[str], content_fts: str) -> int:
    haystack = f" {content_fts} "
    return sum(1 for term in terms if f" {term} " in haystack)


async def _fts_search(query: str, settings: Settings) -> list[Reference]:
    """FTS 召回 + 命中词数过滤。失败只记 warning，返回空。"""
    terms = query_terms(query)
    if not terms:
        return []
    try:
        rows = await repo.search_kb_chunks(
            build_match_query(terms), limit=max(1, settings.rag_recall_k)
        )
    except Exception:  # noqa: BLE001 - 检索失败不能影响对话
        logger.warning("rag fts search failed", exc_info=True)
        return []

    # 短查询的 bigram 会被切得很碎（如「类怎么定义」只剩「定义」可用），
    # 此时允许单个命中；长查询仍要求至少 2 个不同 token，避免噪声。
    configured = max(1, settings.rag_min_match_terms)
    need = min(configured, len(terms)) if len(terms) > 4 else 1

    scored: list[Reference] = []
    for row in rows:
        matched = _matched_count(terms, str(row.get("content_fts") or ""))
        if matched < need:
            continue
        scored.append(
            Reference(
                section_no=str(row.get("section_no") or ""),
                section_title=str(row.get("section_title") or ""),
                content=str(row.get("content") or ""),
                matched=matched,
                score=float(row.get("score") or 0.0),
                chunk_id=int(row.get("id") or 0),
            )
        )

    # 命中词数优先，其次 bm25（负值越小越相关）
    scored.sort(key=lambda r: (-r.matched, r.score))
    return scored


async def _vector_search(query: str, settings: Settings) -> list[Reference]:
    """向量召回外壳：整段限时，任何异常都退化为 FTS-only。

    外层 ``retrieve`` 还有一个总超时；这里必须严格早于它返回，
    否则 ``asyncio.wait_for`` 会连带取消已经完成的 FTS 路。
    """
    if not embeddings.is_configured(settings):
        return []
    # 兼容旧 .env：总超时可能仍配成 300ms，此时给向量路留一个更小的预算
    budget_ms = min(
        max(1, settings.rag_embed_timeout_ms),
        max(50, settings.rag_timeout_ms - 100),
    )
    try:
        return await asyncio.wait_for(
            _vector_search_inner(query, settings, budget_ms / 1000),
            timeout=budget_ms / 1000,
        )
    except TimeoutError:
        logger.warning(
            "rag vector search timed out (%sms); fall back to FTS", budget_ms
        )
        return []
    except Exception as exc:  # noqa: BLE001 - 向量只是增强，失败不能影响 FTS
        # 服务商故障时每个教学轮都会走到这里，不打完整堆栈，避免日志被刷屏
        logger.warning("rag vector search failed; fall back to FTS: %s", exc)
        return []


async def _vector_search_inner(
    query: str, settings: Settings, timeout: float
) -> list[Reference]:
    # 先确认库里有当前模型的向量：模型不匹配或 --no-embedding 入库时，
    # 不为一次注定无用的查询付网络延迟。
    rows = await repo.load_kb_embeddings(settings.embedding_model)
    if not rows:
        return []

    query_vector = await embeddings.embed_query(query, settings, timeout=timeout)
    q = normalize_vector(query_vector)
    if not q or not all(math.isfinite(x) for x in q) or not any(q):
        return []

    vectors: list[list[float]] = []
    valid: list[dict] = []
    skipped = 0
    for row in rows:
        raw = row.get("embedding")
        if raw is None:
            continue
        try:
            arr = unpack_embedding(raw)
        except ValueError:
            skipped += 1
            continue
        if len(arr) != len(q) or not all(math.isfinite(x) for x in arr):
            skipped += 1
            continue
        vectors.append(arr)
        valid.append(row)
    if skipped:
        logger.warning("rag skipped %s malformed/mismatched embeddings", skipped)
    if not vectors:
        return []

    # 先过滤阈值再取 Top-K：阈值是硬门槛，不应被 Top-K 截断顺序影响
    threshold = min(1.0, max(-1.0, settings.rag_min_cosine))
    scored = [
        (min(1.0, max(-1.0, _dot(arr, q))), row)
        for arr, row in zip(vectors, valid)
    ]
    keep = [item for item in scored if item[0] >= threshold]
    if not keep:
        return []
    keep.sort(key=lambda item: -item[0])

    refs: list[Reference] = []
    for cosine, row in keep[: max(1, settings.rag_recall_k)]:
        refs.append(
            Reference(
                section_no=str(row.get("section_no") or ""),
                section_title=str(row.get("section_title") or ""),
                content=str(row.get("content") or ""),
                matched=0,
                score=cosine,
                chunk_id=int(row.get("id") or 0),
                cosine=cosine,
            )
        )
    return refs


def _rrf_fuse(
    fts_refs: list[Reference], vec_refs: list[Reference], settings: Settings
) -> list[Reference]:
    """Reciprocal Rank Fusion：两路都命中的切片得分相加，再取 Top-K。

    注意 ``rag_min_match_terms`` 只过滤 FTS 候选；向量候选由 ``rag_min_cosine``
    把关，不参与关键词命中数门槛。融合后 ``Reference.score`` 是 RRF 分数，
    不再保留 bm25；``matched`` 仍表示 FTS 命中 token 数，向量-only 为 0。
    """
    k = max(1, settings.rag_rrf_k)
    merged: dict[int, Reference] = {}
    scores: dict[int, float] = {}

    for refs in (fts_refs, vec_refs):
        for rank, ref in enumerate(refs, 1):
            key = ref.chunk_id if ref.chunk_id > 0 else -id(ref)
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
            existing = merged.get(key)
            if existing is None:
                merged[key] = ref
            elif ref.cosine and not existing.cosine:
                merged[key] = replace(existing, cosine=ref.cosine)

    out = [replace(ref, score=scores[key]) for key, ref in merged.items()]
    out.sort(key=lambda r: (-r.score, -r.matched, -r.cosine, r.chunk_id))
    return out[: max(0, settings.rag_top_k)]


async def search(query: str, settings: Settings) -> list[Reference]:
    """FTS + 向量并行召回，RRF 融合。任一路失败都不影响另一路。"""
    query = (query or "").strip()
    if not query or settings.rag_top_k <= 0:
        return []

    results = await asyncio.gather(
        _fts_search(query, settings),
        _vector_search(query, settings),
        return_exceptions=True,
    )
    fts_refs = results[0] if isinstance(results[0], list) else []
    vec_refs = results[1] if isinstance(results[1], list) else []
    for result in results:
        if isinstance(result, BaseException):
            logger.warning("rag search path failed: %s", result)
    return _rrf_fuse(fts_refs, vec_refs, settings)


def render_references(refs: list[Reference], max_chars: int) -> str:
    """渲染成生成 prompt 的「教材参考」正文，超预算截断。"""
    if not refs or max_chars <= 0:
        return ""
    lines: list[str] = []
    total = 0
    for i, ref in enumerate(refs, 1):
        header = f"[{i}] {ref.section_no} {ref.section_title}".strip()
        body = f"{header}｜{ref.content.strip()}"
        if total + len(body) > max_chars:
            remain = max_chars - total
            if remain < 80:
                break
            body = body[:remain].rstrip("，。；、,.; ") + "……"
        lines.append(body)
        total += len(body)
        if total >= max_chars:
            break
    return "\n".join(lines)


async def retrieve(query: str, settings: Settings) -> str:
    """带超时与全路径降级的检索入口；任何失败都返回空串。"""
    if not settings.rag_enabled or not (query or "").strip():
        return ""
    try:
        refs = await asyncio.wait_for(
            search(query, settings),
            timeout=max(1, settings.rag_timeout_ms) / 1000,
        )
    except TimeoutError:
        logger.warning("rag retrieve timed out (%sms)", settings.rag_timeout_ms)
        return ""
    except Exception:  # noqa: BLE001 - 教材检索绝不能影响对话
        logger.warning("rag retrieve failed; fall back to no references", exc_info=True)
        return ""
    return render_references(refs, settings.rag_max_chars)
