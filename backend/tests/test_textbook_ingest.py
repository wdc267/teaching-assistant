from __future__ import annotations

import sqlite3

import pytest
from sqlmodel import select

from app.config import get_settings
from app.db import session as db_session
from app.db.models import KbBook, KbChunk
from app.services import knowledge
from app.services import textbook_ingest as ti
from scripts import ingest_textbook


def _spec(no: str = "2.3", title: str = "字符串", page: int = 0, part: str = "第一部分 基础知识",
          chapter: str = "第2章 变量和简单数据类型") -> ti.SectionSpec:
    return ti.SectionSpec(
        part=part,
        chapter=chapter,
        section_no=no,
        section_title=title,
        page_start=page,
        page_end=page,
    )


# ---------- 清洗 ----------
def test_clean_page_removes_header_footer_and_pua():
    text = (
        "18  第2 章 变量和简单数据类型 \n\n"
        "2.3 字符串  19 \n\n"
        "字符串就是一系列字符。\n\n"
        "图灵社区会员 江子涛Tesla 专享 尊重版权\n"
        " name = \"ada\"\n"
    )
    cleaned = ti.clean_page(text)
    assert "第2 章" not in cleaned
    assert "2.3 字符串  19" not in cleaned
    assert "图灵社区会员" not in cleaned
    assert "" not in cleaned
    assert 'name = "ada"' in cleaned


def test_clean_page_removes_side_number_column_and_keeps_indent():
    lines = ["正文第一段。", ""]
    lines += [str(i) for i in range(1, 21)]
    lines += ["", "for i in range(3):", "    print(i)", ""]
    cleaned = ti.clean_page("\n".join(lines))
    assert "\n1\n" not in f"\n{cleaned}\n"
    assert "for i in range(3):" in cleaned
    assert "    print(i)" in cleaned


def test_clean_page_keeps_short_number_output():
    cleaned = ti.clean_page("结果是：\n1\n2\n3\n")
    assert "1\n2\n3" in cleaned


def test_clean_page_collapses_excess_blank_lines():
    assert ti.clean_page("a\n\n\n\n\nb") == "a\n\nb"


# ---------- 按书签切节 ----------
def test_split_sections_trims_at_next_heading_on_same_page():
    pages = [
        ti.PageText(
            page=0,
            text=(
                "2.3 字符串\n"
                "2.3 的正文\n\n"
                "2.4 字典\n"
                "2.4 的正文\n"
            ),
        )
    ]
    specs = [
        ti.SectionSpec("第一部", "第2章", "2.3", "字符串", 0, 0),
        ti.SectionSpec("第一部", "第2章", "2.4", "字典", 0, 0),
    ]
    sections = ti.split_sections(pages, specs)
    assert sections[0].content == "2.3 的正文"
    assert sections[1].content == "2.4 的正文"


def test_split_sections_falls_back_when_heading_missing():
    pages = [ti.PageText(page=0, text="没有标题的正文")]
    sections = ti.split_sections(pages, [_spec()])
    assert "没有标题的正文" in sections[0].content


def test_compute_page_ranges_uses_next_section_start():
    specs = [_spec("2.3", "a", page=10), _spec("2.4", "b", page=20)]
    out = ti.compute_page_ranges(specs, page_count=30)
    assert out[0].page_end == 20  # 下一页的标题之前截断，所以包含该页
    assert out[1].page_end == 29


# ---------- 切块 ----------
def test_long_prose_is_split_with_overlap():
    text = "这是一个用来测试切块的长句子。" * 60
    section = ti.SectionText(spec=_spec(), content=text)
    chunks = ti.chunk_section(section, chunk_chars=300, overlap=50)
    assert len(chunks) >= 3
    assert all(c.chunk_type == "prose" for c in chunks)
    assert chunks[1].content.startswith(chunks[0].content[-50:])


def test_code_block_is_kept_whole_and_not_merged_into_prose():
    content = (
        "这一段的说明文字足够长，用来确保它不会被当成噪声丢掉。\n\n"
        "for i in range(3):\n"
        "    print(i)\n\n"
        "这是代码之后的另一段说明文字，也足够长。\n"
    )
    chunks = ti.chunk_section(ti.SectionText(spec=_spec(), content=content))
    types = [c.chunk_type for c in chunks]
    assert "code" in types
    code = next(c for c in chunks if c.chunk_type == "code")
    assert "for i in range(3):" in code.content
    assert "print(i)" in code.content
    prose = " ".join(c.content for c in chunks if c.chunk_type == "prose")
    assert "range(3)" not in prose


def test_long_code_is_truncated_with_marker():
    code = "\n".join(f"print({i})" for i in range(200))
    content = f"这里是说明文字，长度足够保留。\n\n{code}\n"
    chunks = ti.chunk_section(ti.SectionText(spec=_spec(), content=content))
    code_chunk = next(c for c in chunks if c.chunk_type == "code")
    assert code_chunk.content.endswith("（代码块已截断）")
    assert len(code_chunk.content) <= ti.MAX_CODE_CHARS + 20


def test_exercise_is_classified_separately():
    content = (
        "这一节介绍字符串的基本用法，正文内容足够长。\n\n"
        "动手试一试\n\n"
        "2-1 简单消息：把一条消息存储到变量中，再打印出来。\n"
    )
    chunks = ti.chunk_section(ti.SectionText(spec=_spec(), content=content))
    assert any(c.chunk_type == "exercise" for c in chunks)
    exercise = next(c for c in chunks if c.chunk_type == "exercise")
    assert "2-1 简单消息" in exercise.content


def test_project_part_is_not_prose():
    spec = _spec(
        no="12.1",
        title="项目准备",
        part="第二部分 项目",
        chapter="第12章 武装飞船",
    )
    chunks = ti.chunk_section(
        ti.SectionText(spec=spec, content="这是项目章节里的一段说明文字，长度足够。" * 2)
    )
    assert chunks and all(c.chunk_type == "project" for c in chunks)


def test_chinese_keyword_line_is_not_code():
    content = "if 语句用于条件判断，这一句是中文说明而不是代码。\n"
    chunks = ti.chunk_section(ti.SectionText(spec=_spec(), content=content))
    assert chunks[0].chunk_type == "prose"


def test_short_prose_is_dropped():
    chunks = ti.chunk_section(ti.SectionText(spec=_spec(), content="如下所示："))
    assert chunks == []


def test_indented_chinese_prose_is_not_code():
    content = (
        "收费标准如下，这一句用来保证切片长度足够：\n"
        " 4岁以下免费；\n"
        " 4~18岁收费5美元；\n"
        " 18岁（含）以上收费10美元。\n"
    )
    chunks = ti.chunk_section(ti.SectionText(spec=_spec(), content=content))
    assert chunks
    assert all(c.chunk_type == "prose" for c in chunks)


def test_subscript_assignment_and_call_are_code():
    content = (
        "这一段的说明文字足够长，用来保留前面的散文内容。\n\n"
        "alien_0['color'] = 'green'\n"
        "alien_0['points'] = 5\n\n"
        "greet_user('jesse')\n"
        "greet_user('sarah')\n"
    )
    chunks = ti.chunk_section(ti.SectionText(spec=_spec(), content=content))
    code = "\n".join(c.content for c in chunks if c.chunk_type == "code")
    assert "alien_0['color']" in code
    assert "greet_user('jesse')" in code


# ---------- 入库与向量化 ----------
def _chunk(
    no: str = "2.3", kind: str = "prose", content: str = "字符串就是一系列字符。"
) -> ti.TextChunk:
    return ti.TextChunk(
        part="第一部分 基础知识",
        chapter="第2章 变量和简单数据类型",
        section_no=no,
        section_title="字符串",
        page_start=0,
        page_end=0,
        chunk_type=kind,
        content=content,
    )


async def test_embed_prose_only_embeds_prose_and_normalizes(monkeypatch):
    chunks = [_chunk(kind="prose"), _chunk(kind="code", content="print(1)")]
    seen: dict[str, list[str]] = {}

    async def fake_embed(texts, settings, **kwargs):
        seen["texts"] = list(texts)
        return [[3.0, 4.0]]

    monkeypatch.setattr(ingest_textbook.embeddings, "embed_texts", fake_embed)

    blobs = await ingest_textbook._embed_prose(chunks, get_settings())

    assert seen["texts"] == ["字符串｜字符串就是一系列字符。"]
    assert blobs[1] is None
    assert knowledge.unpack_embedding(blobs[0]) == pytest.approx([0.6, 0.8])


async def test_embed_prose_skips_api_without_prose(monkeypatch):
    async def fail(*_args, **_kwargs):
        raise AssertionError("embedding API must not be called")

    monkeypatch.setattr(ingest_textbook.embeddings, "embed_texts", fail)

    blobs = await ingest_textbook._embed_prose(
        [_chunk(kind="code", content="print(1)")], get_settings()
    )

    assert blobs == [None]


async def test_write_chunks_persists_embeddings_and_model(db, tmp_db_url):
    blobs = [knowledge.pack_embedding([1.0, 0.0]), None]
    chunks = [_chunk(kind="prose"), _chunk(kind="code", content="print(1)")]

    book_id, count = await ingest_textbook.write_chunks(
        tmp_db_url,
        title="测试教材",
        edition="t",
        source_hash="hash-embed",
        page_count=1,
        chunks=chunks,
        embeddings_blobs=blobs,
        embedding_model="m1",
    )

    assert count == 2
    async with db_session.SessionFactory() as session:
        book = (
            await session.exec(select(KbBook).where(KbBook.id == book_id))
        ).one()
        rows = (
            await session.exec(
                select(KbChunk)
                .where(KbChunk.book_id == book_id)
                .order_by(KbChunk.id)
            )
        ).all()

    assert book.embedding_model == "m1"
    assert len(rows) == 2
    prose = next(row for row in rows if row.chunk_type == "prose")
    code = next(row for row in rows if row.chunk_type == "code")
    assert prose.embedding is not None
    assert code.embedding is None


async def test_write_chunks_rejects_model_without_blobs(tmp_db_url):
    with pytest.raises(ValueError):
        await ingest_textbook.write_chunks(
            tmp_db_url,
            title="t",
            edition="t",
            source_hash="h-mismatch",
            page_count=0,
            chunks=[_chunk()],
            embedding_model="m1",
        )


async def test_write_chunks_migrates_old_kb_books_schema(tmp_path):
    db_path = tmp_path / "old.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE kb_books (
            id INTEGER NOT NULL PRIMARY KEY,
            title VARCHAR(200) NOT NULL DEFAULT '',
            edition VARCHAR(100) NOT NULL DEFAULT '',
            source_hash VARCHAR(64) NOT NULL,
            page_count INTEGER NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL
        );
        """
    )
    conn.commit()
    conn.close()

    url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    book_id, count = await ingest_textbook.write_chunks(
        url,
        title="旧库迁移",
        edition="t",
        source_hash="h-old",
        page_count=1,
        chunks=[_chunk()],
    )

    assert book_id > 0
    assert count == 1
    conn = sqlite3.connect(db_path)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(kb_books)")}
    conn.close()
    assert "embedding_model" in columns
