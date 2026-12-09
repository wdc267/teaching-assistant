"""把教材 PDF 切片写入本地 SQLite（附录 B4.6）。

用法（在 backend/ 下）：
    uv run python -m scripts.ingest_textbook \
        --pdf "D:/path/to/textbook.pdf" \
        --db sqlite+aiosqlite:///./data/rag.db

默认对 prose 切片做 embedding（需要 EMBEDDING_* 配置）；加 ``--no-embedding``
只建 FTS 索引。PDF 与切片只存本地，不提交、不导出。重复导入同一 PDF 会先删后插。
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import re
import sys
from pathlib import Path

from pypdf import PdfReader
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import get_settings
from app.db.models import KbBook, KbChunk
from app.db.session import create_engine, ensure_kb_fts, migrate_schema
from app.llm import embeddings
from app.services.knowledge import pack_embedding, tokenize_fts
from app.services.textbook_ingest import (
    PageText,
    SectionSpec,
    SectionText,
    TextChunk,
    chunk_section,
    compute_page_ranges,
    split_sections,
)

_PART_RE = re.compile(r"^第\s*[一二三四五六七八九十\d]+\s*部分")
_CHAPTER_RE = re.compile(r"^第\s*\d+\s*章")
_SECTION_RE = re.compile(r"^(\d+)\.(\d+)(?!\.\d)\s*(.+)$")
_SPACE_RE = re.compile(r"\s+")


def _clean_title(title: str) -> str:
    return _SPACE_RE.sub(" ", (title or "").strip())


def collect_specs(reader: PdfReader) -> list[SectionSpec]:
    """递归解析书签：部 → 章 → ``x.y`` 节。只收二级节号。"""
    specs: list[SectionSpec] = []
    seen: set[str] = set()
    part = ""
    chapter = ""

    def walk(items) -> None:  # type: ignore[no-untyped-def]
        nonlocal part, chapter
        for item in items:
            if isinstance(item, list):
                walk(item)
                continue
            title = _clean_title(str(getattr(item, "title", "") or ""))
            try:
                page = reader.get_destination_page_number(item)
            except Exception:  # noqa: BLE001 - 个别坏书签直接跳过
                continue
            if page is None or page < 0:
                continue

            if _PART_RE.match(title):
                part, chapter = title, ""
                continue
            if _CHAPTER_RE.match(title):
                chapter = title
                continue

            match = _SECTION_RE.match(title)
            if not match:
                continue
            section_no = f"{match.group(1)}.{match.group(2)}"
            if section_no in seen:
                continue
            seen.add(section_no)
            specs.append(
                SectionSpec(
                    part=part,
                    chapter=chapter,
                    section_no=section_no,
                    section_title=match.group(3).strip(),
                    page_start=page,
                    page_end=page,
                )
            )

    walk(reader.outline)
    return specs


def build_chunks(
    pdf_path: Path, *, chunk_chars: int, overlap: int
) -> tuple[PdfReader, list[TextChunk], int]:
    reader = PdfReader(str(pdf_path))
    page_count = len(reader.pages)
    specs = compute_page_ranges(collect_specs(reader), page_count)
    pages = [
        PageText(page=i, text=page.extract_text() or "")
        for i, page in enumerate(reader.pages)
    ]
    sections: list[SectionText] = split_sections(pages, specs)

    chunks: list[TextChunk] = []
    for section in sections:
        if not section.content.strip():
            continue
        chunks.extend(
            chunk_section(section, chunk_chars=chunk_chars, overlap=overlap)
        )
    return reader, chunks, page_count


def _count_types(chunks: list[TextChunk]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for chunk in chunks:
        counts[chunk.chunk_type] = counts.get(chunk.chunk_type, 0) + 1
    return counts


async def _embed_prose(
    chunks: list[TextChunk], settings
) -> list[bytes | None]:  # type: ignore[no-untyped-def]
    """只向量化 prose；标题拼进正文，提高概念召回。返回与 chunks 等长的 BLOB 列表。"""
    indexes = [i for i, chunk in enumerate(chunks) if chunk.chunk_type == "prose"]
    out: list[bytes | None] = [None] * len(chunks)
    if not indexes:
        return out
    texts = [f"{chunks[i].section_title}｜{chunks[i].content}" for i in indexes]
    vectors = await embeddings.embed_texts(
        texts,
        settings,
        batch_size=settings.embedding_batch_size,
        timeout=settings.embedding_timeout,
        max_retries=2,
    )
    if len(vectors) != len(indexes):
        raise embeddings.EmbeddingError(
            f"embedding count mismatch: expected {len(indexes)}, got {len(vectors)}"
        )
    for index, vector in zip(indexes, vectors):
        out[index] = pack_embedding(vector)
    return out


async def write_chunks(
    db_url: str,
    *,
    title: str,
    edition: str,
    source_hash: str,
    page_count: int,
    chunks: list[TextChunk],
    embeddings_blobs: list[bytes | None] | None = None,
    embedding_model: str = "",
) -> tuple[int, int]:
    if embeddings_blobs is not None and len(embeddings_blobs) != len(chunks):
        raise ValueError("embeddings_blobs 必须与 chunks 等长")
    has_blobs = bool(embeddings_blobs) and any(b is not None for b in embeddings_blobs)
    if has_blobs != bool(embedding_model):
        raise ValueError("embedding_model 与 embeddings_blobs 必须同时提供或同时为空")
    engine = create_engine(db_url)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(SQLModel.metadata.create_all)
            # create_all 不补旧库的新列；入库可能先于服务启动，必须在这里迁移
            await conn.run_sync(migrate_schema)
            await conn.run_sync(ensure_kb_fts)

        async with factory() as db:
            book = (
                await db.exec(select(KbBook).where(KbBook.source_hash == source_hash))
            ).first()
            if book is None:
                book = KbBook(
                    title=title,
                    edition=edition,
                    source_hash=source_hash,
                    page_count=page_count,
                    embedding_model=embedding_model,
                )
                db.add(book)
                await db.flush()
            else:
                # 幂等：先清 FTS 与旧切片，再重插
                await db.execute(
                    text(
                        "DELETE FROM kb_chunks_fts WHERE chunk_id IN "
                        "(SELECT id FROM kb_chunks WHERE book_id = :bid)"
                    ),
                    {"bid": book.id},
                )
                await db.execute(
                    text("DELETE FROM kb_chunks WHERE book_id = :bid"),
                    {"bid": book.id},
                )
                book.title = title
                book.edition = edition
                book.page_count = page_count
                book.embedding_model = embedding_model
                await db.flush()

            rows: list[KbChunk] = []
            for index, chunk in enumerate(chunks):
                row = KbChunk(
                    book_id=book.id,
                    part=chunk.part,
                    chapter=chunk.chapter,
                    section_no=chunk.section_no,
                    section_title=chunk.section_title,
                    page_start=chunk.page_start,
                    page_end=chunk.page_end,
                    chunk_type=chunk.chunk_type,
                    content=chunk.content,
                    content_fts=" ".join(tokenize_fts(chunk.content)),
                    embedding=(
                        embeddings_blobs[index] if embeddings_blobs is not None else None
                    ),
                )
                db.add(row)
                rows.append(row)
            await db.flush()

            fts_rows = [
                {"id": row.id, "fts": row.content_fts}
                for row in rows
                if row.chunk_type == "prose" and row.content_fts
            ]
            if fts_rows:
                await db.execute(
                    text(
                        "INSERT INTO kb_chunks_fts (chunk_id, content_fts) "
                        "VALUES (:id, :fts)"
                    ),
                    fts_rows,
                )
            await db.commit()
            return int(book.id), len(rows)
    finally:
        await engine.dispose()


def _print_samples(chunks: list[TextChunk], wanted: tuple[str, ...] = ("2.3", "3.2", "6.2")) -> None:
    for section_no in wanted:
        sample = next(
            (
                c
                for c in chunks
                if c.section_no == section_no and c.chunk_type == "prose"
            ),
            None,
        )
        if sample:
            print(f"\n--- 样例 {section_no} {sample.section_title} ---")
            print(sample.content[:300])


def main() -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(description="把教材 PDF 切片写入 SQLite")
    parser.add_argument("--pdf", default=settings.rag_source_pdf)
    parser.add_argument("--db", default=settings.database_url)
    parser.add_argument("--title", default="")
    parser.add_argument("--edition", default="2016 中文版")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--limit", type=int, default=0, help="只处理前 N 节，调试用")
    parser.add_argument("--samples", action="store_true", help="打印清洗样例")
    parser.add_argument(
        "--no-embedding",
        action="store_true",
        help="跳过向量化，只建 FTS 索引（行为与旧版 FTS-only 一致）",
    )
    args = parser.parse_args()

    if not args.pdf:
        print("缺少 PDF 路径：用 --pdf 或设置 RAG_SOURCE_PDF", file=sys.stderr)
        return 2
    pdf_path = Path(args.pdf)
    if not pdf_path.is_file():
        print(f"PDF 不存在：{pdf_path}", file=sys.stderr)
        return 2

    reader, chunks, page_count = build_chunks(
        pdf_path,
        chunk_chars=settings.rag_chunk_chars,
        overlap=settings.rag_chunk_overlap,
    )
    if args.limit > 0:
        allowed = {s.section_no for s in collect_specs(reader)[: args.limit]}
        chunks = [c for c in chunks if c.section_no in allowed]

    counts = _count_types(chunks)
    print(
        f"页数 {page_count}，切片 {len(chunks)}："
        + "，".join(f"{k} {v}" for k, v in sorted(counts.items()))
    )
    if args.samples:
        _print_samples(chunks)

    if args.dry_run:
        return 0

    if not args.no_embedding and not embeddings.is_configured(settings):
        print(
            "未配置 EMBEDDING_BASE_URL / EMBEDDING_MODEL：请先配置，"
            "或加 --no-embedding 只建 FTS 索引。",
            file=sys.stderr,
        )
        return 2

    embedding_blobs: list[bytes | None] = [None] * len(chunks)
    embedding_model = ""
    if not args.no_embedding:
        prose_count = sum(1 for c in chunks if c.chunk_type == "prose")
        print(
            f"开始向量化 {prose_count} 个 prose 切片"
            f"（{settings.embedding_model}，batch={settings.embedding_batch_size}）..."
        )
        try:
            embedding_blobs = asyncio.run(_embed_prose(chunks, settings))
        except Exception as exc:  # noqa: BLE001 - 入库失败必须显式退出
            print(
                f"embedding 失败：{exc}\n未写入数据库。可重试，或加 --no-embedding。",
                file=sys.stderr,
            )
            return 1
        embedding_model = settings.embedding_model

    title = args.title or (reader.metadata.title if reader.metadata else "") or pdf_path.stem
    source_hash = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    book_id, written = asyncio.run(
        write_chunks(
            args.db,
            title=str(title),
            edition=args.edition,
            source_hash=source_hash,
            page_count=page_count,
            chunks=chunks,
            embeddings_blobs=embedding_blobs,
            embedding_model=embedding_model,
        )
    )
    print(f"已写入 book_id={book_id}，{written} 个切片 → {args.db}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
